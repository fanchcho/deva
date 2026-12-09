"""Child turns with isolated histories, durable continuation and concurrent execution."""
from copy import deepcopy
import hashlib
import json

from deva_cli.core.agent import run_turn
from deva_cli.infrastructure.persistence.session import Session
from deva_cli.core.context import active_history

READ_TOOLS = {"read_file", "list_dir", "glob", "grep", "run_command"}
EXCLUDED = {"ask_user", "run_subagent", "send_to_subagent", "stop_subagent", "subagent_status", "skill", "memory_write", "memory_delete",
            "create_member", "member_send", "member_stop", "member_status"}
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
    spec("run_subagent", "Run a child using the current model; returns its ID. "
         "General, Explore, Research, Plan use isolated context; fork copies current context. "
         "Runs in background by default; foreground=true waits for its conclusion. "
         "Children cannot delegate. Nested actions require the same approval. Completion is delivered automatically.",
         {**{k: {"type": "string"} for k in ("agent", "prompt", "description")},
          "foreground": {"type": "boolean"}}, ["prompt"]),
    spec("send_to_subagent", "Continue a child from this parent session by ID, retaining its own history. "
         "Runs in background unless foreground=true. Busy children reject overlapping turns.",
         {**{k: {"type": "string"} for k in ("to", "message", "description")},
          "foreground": {"type": "boolean"}}, ["to", "message"]),
    spec("subagent_status", "Inspect child status and latest conclusion; completion is delivered automatically.",
         {"to": {"type": "string"}}, []),
    spec("stop_subagent", "Stop a child when its task is cancelled. In-flight model requests finish before stopping.",
         {"to": {"type": "string"}}, ["to"]),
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
        from deva_cli.application.jobs import Jobs
        self.jobs = Jobs(parent, provider, tools, max_steps)
        self.members = None
        self.emit = None

    def execute(self, name, arguments, call_id):
        args = json.loads(arguments)
        schema = next(s["function"]["parameters"] for s in SPECS if s["function"]["name"] == name)
        if (not isinstance(args, dict) or set(args) - set(schema["properties"])
                or not set(schema["required"]) <= set(args)):
            raise ValueError("arguments must match the subagent schema")
        if any(not isinstance(v, str) for k, v in args.items() if k != "foreground"):
            raise ValueError("subagent text arguments must be strings")
        if "foreground" in args and not isinstance(args["foreground"], bool):
            raise ValueError("foreground must be a boolean")
        if name == "subagent_status":
            records = list(self.parent.jobs.values())
            return json.dumps([r for r in records if not args.get("to") or r["id"] == args["to"]], ensure_ascii=False)
        if name == "stop_subagent":
            if args["to"] not in self.parent.jobs:
                raise ValueError("subagent does not belong to this parent session")
            return json.dumps(self.jobs.stop(args["to"]))
        prompt = args["prompt" if name == "run_subagent" else "message"].strip()
        if not prompt:
            raise ValueError("subagent prompt is empty")
        if name == "run_subagent":
            child = self.create(args, call_id)
        else:
            try:
                child = Session(self.parent.workspace, args["to"])
            except FileNotFoundError:
                from deva_cli.infrastructure.desktop.subagent_exchange import import_subagent
                child = import_subagent(self, args["to"])
        if not child.subagent or child.subagent["parent"] != self.parent.id:
            if name != "send_to_subagent" or not self.parent.desktop_origin or not self.tools.extensions:
                raise ValueError("subagent does not belong to this parent session")
            from deva_cli.infrastructure.desktop.subagent_exchange import import_subagent
            child = import_subagent(self, args["to"])
        if child.id in self.jobs.active:
            raise ValueError("child is busy; wait for completion before continuing")
        if name == "send_to_subagent":
            from deva_cli.infrastructure.desktop.subagent_exchange import refresh_subagent
            refresh_subagent(self, child)
        if call_id:
            ids = child.subagent.setdefault("tool_ids", [child.subagent.get("origin_tool_id", call_id)])
            if call_id not in ids:
                ids.append(call_id)
        if not args.get("foreground", False):
            return json.dumps(self.jobs.launch(child, prompt, call_id), ensure_ascii=False)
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

    def deliver(self, wait=False):
        delivered, needs_model = False, False
        def event(value):
            nonlocal needs_model
            if self.members:
                needs_model = self.members.event(value) or needs_model
        self.jobs.collect(wait=wait, on_event=event)
        for record in list(self.parent.jobs.values()):
            if record["status"] in ("queued", "running", "cancelling") or record.get("delivered"):
                continue
            member = next((m for m in self.parent.members if m.get("cliSessionId", m["sessionId"]) == record["id"]), None)
            for report in record.get("reports", []):
                if self.members and member and report.get("toolUseId"):
                    event({"kind": "report", "id": record["id"], **report})
            conclusions = [r["task"] + "\n" + r["conclusion"] for r in record.get("reports", [])
                           if not r.get("toolUseId")]
            conclusions.append(record.get("result", ""))
            conclusion = "\n\n".join(conclusions)[:24000]
            needs_model = self.append_conclusion(record, member, conclusion, record.get("task")) or needs_model
            record["delivered"] = True
            if self.members:
                self.members.completed(record)
            delivered = True
        if delivered:
            self.parent.save()
        return needs_model or bool(self.jobs.active)

    def append_conclusion(self, record, member, conclusion, task=None, report=None):
        partial = report is not None
        if member and (partial or record["status"] == "done") and not (report if partial else record.get("report")):
            headline = member["name"] + "已完成：" + (task or member.get("task", ""))
            self.parent.messages.extend([
                {"role": "user", "content": "⟦deva:notify⟧" + headline + "\n<成员通知>\n成员直接交回结论，下一条是它的原话。\n</成员通知>"},
                {"role": "assistant", "content": headline + "\n\n" + conclusion}])
            if self.emit:
                self.emit(headline + "\n\n" + conclusion)
            return False
        self.parent.messages.append({"role": "user", "content":
            "⟦deva:auto⟧ Background " + record["kind"] + " " + record["id"] + " " +
            ("partial " + (task or "") if partial else record["status"]) + ":\n" +
            (("Member request: " + record["report_reason"] + "\n") if not partial and record.get("report_reason") else "") + conclusion})
        return True

    def close(self):
        self.jobs.close()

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
                          "origin_tool_id": call_id, "system": system, "tools": sorted(names), "tool_ids": [call_id],
                          "desktop_tools": [{"name": s["function"]["name"], "description": s["function"]["description"],
                                             "inputSchema": s["function"]["parameters"]}
                                            for s in self.tools.specs() if s["function"]["name"] in names]}
        child.save()
        return child
