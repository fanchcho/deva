"""Foreground child turns with isolated history, inherited approval and durable continuation."""
from copy import deepcopy
import hashlib
import json

from .agent import run_turn
from .session import Session
from .context import active_history

READ_TOOLS = {"read_file", "list_dir", "glob", "grep", "run_command"}
EXCLUDED = {"run_subagent", "send_to_subagent", "skill", "memory_write", "memory_delete"}
PROMPTS = {
    "general": "Complete the assigned task and return its conclusion with evidence.",
    "explore": "Locate facts in the workspace. Search broadly, then read matching excerpts. "
               "Return absolute paths and line numbers. Do not edit or review; commands are for read-only queries.",
    "plan": "Research the existing implementation without edits. Return implementation steps, relevant paths, "
            "tradeoffs, risks and validation. Commands are for read-only queries.",
    "research": "Research official documentation and primary sources. Verify the relevant versions, cite URLs, "
                "distinguish facts from inference. Do not edit; commands are only for retrieval and read-only queries.",
}


def spec(name, description, properties, required):
    return {"type": "function", "function": {"name": name, "description": description,
            "parameters": {"type": "object", "properties": properties, "required": required,
                           "additionalProperties": False}}}


SPECS = [
    spec("run_subagent", "Run a foreground child using the current model; wait for its conclusion and ID. "
         "General, Explore, Research, Plan use isolated context; fork copies current context. "
         "Calls run sequentially in CLI. Children cannot delegate. Nested actions require the same approval.",
         {**{k: {"type": "string"} for k in ("agent", "prompt", "description")},
          "foreground": {"type": "boolean", "const": True}}, ["prompt"]),
    spec("send_to_subagent", "Continue a child from this parent session by ID, retaining its own history. "
         "Runs in the foreground and returns its latest conclusion.",
         {**{k: {"type": "string"} for k in ("to", "message", "description")},
          "foreground": {"type": "boolean", "const": True}}, ["to", "message"]),
]


class ChildTools:
    extensions = None
    subagents = None

    def __init__(self, parent, names):
        self.parent = parent
        self.names = set(names) - EXCLUDED

    def specs(self):
        return [s for s in self.parent.specs() if s["function"]["name"] in self.names]

    def execute(self, name, arguments, call_id=None):
        if name not in {s["function"]["name"] for s in self.specs()}:
            return "Tool error: tool unavailable to this subagent"
        return self.parent.execute(name, arguments, call_id)


class Subagents:
    specs = SPECS

    def __init__(self, parent, provider, tools, max_steps=20):
        self.parent, self.provider, self.tools = parent, provider, tools
        self.max_steps = max_steps
        self.system = ""

    def execute(self, name, arguments, call_id):
        args = json.loads(arguments)
        schema = next(s["function"]["parameters"] for s in SPECS if s["function"]["name"] == name)
        if (not isinstance(args, dict) or set(args) - set(schema["properties"])
                or not set(schema["required"]) <= set(args)):
            raise ValueError("arguments must match the subagent schema")
        if any(not isinstance(v, str) for k, v in args.items() if k != "foreground"):
            raise ValueError("subagent text arguments must be strings")
        if "foreground" in args and args["foreground"] is not True:
            raise ValueError("CLI subagents currently require foreground=true")
        prompt = args["prompt" if name == "run_subagent" else "message"].strip()
        if not prompt:
            raise ValueError("subagent prompt is empty")
        child = self.create(args, call_id) if name == "run_subagent" else Session(self.parent.workspace, args["to"])
        if not child.subagent or child.subagent["parent"] != self.parent.id:
            raise ValueError("subagent does not belong to this parent session")
        emit = []
        owner = self.tools.checkpoint_owner
        self.tools.checkpoint_owner = call_id
        try:
            run_turn(child, self.provider, ChildTools(self.tools, child.subagent["tools"]), prompt,
                     emit.append, self.max_steps, child.subagent["system"])
            result = emit[-1] if emit else "No textual conclusion was returned."
        except (RuntimeError, OSError, ValueError) as exc:
            result = "Subagent incomplete: " + str(exc)
        finally:
            self.tools.checkpoint_owner = owner
        return result[:24000] + f"\n[Subagent ID: {child.id}; agent: {child.subagent['agent']}]"

    def create(self, args, call_id):
        if not isinstance(call_id, str) or not call_id:
            raise ValueError("subagent launch requires a tool call ID")
        ident = "sub-" + hashlib.sha256((self.parent.id + ":" + call_id).encode()).hexdigest()[:24]
        child = Session(self.parent.workspace)
        # IDs are derived from the parent and invocation so interrupted launches are never replayed silently.
        child.id = ident
        child.path = child.path.with_name(ident + ".json")
        if not child.path.resolve().is_relative_to(self.parent.workspace):
            raise ValueError("subagent path escapes workspace")
        if child.path.exists():
            raise ValueError(f"subagent already created: {ident}; use send_to_subagent to inspect or continue")
        agent = args.get("agent", "General").strip().lower()
        if agent not in (*PROMPTS, "fork"):
            agent = "general"
        names = {s["function"]["name"] for s in self.tools.specs()} - EXCLUDED
        if agent not in ("general", "fork"):
            names &= READ_TOOLS | (set(self.tools.mcp.routes) if self.tools.mcp else set())
        if agent == "fork":
            child.messages = deepcopy(active_history(self.parent))
            # The current assistant call may have unfinished siblings. Exclude that invocation and all its results.
            for i in range(len(child.messages) - 1, -1, -1):
                if any(c["id"] == call_id for c in child.messages[i].get("tool_calls", [])):
                    child.messages = child.messages[:i]
                    break
            system = self.system
        else:
            system = ("You are a subagent working in " + str(self.parent.workspace) + ". "
                      "Honor workspace AGENTS.md. You cannot ask the user or delegate. "
                      "Do not claim actions without evidence. " + PROMPTS[agent])
            instructions = self.parent.workspace / "AGENTS.md"
            if instructions.is_file() and instructions.resolve().is_relative_to(self.parent.workspace):
                system += "\n" + instructions.read_text(encoding="utf-8")
        child.subagent = {"parent": self.parent.id, "agent": agent, "description": args.get("description", ""),
                          "origin_tool_id": call_id, "system": system, "tools": sorted(names)}
        child.save()
        return child
