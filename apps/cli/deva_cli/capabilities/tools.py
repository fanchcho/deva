"""The first CLI tool set uses the desktop's established tool names."""
import json
import os
import signal
import subprocess
import time
from deva_cli.capabilities.search import search
from deva_cli.capabilities.memory_write import mutate_memory


DEFINITIONS = {
    "read_file": ("Read a UTF-8 text file in the workspace.", {"path": "string"}),
    "list_dir": ("List a workspace directory.", {"path": "string"}),
    "write_file": ("Write a UTF-8 file, replacing existing content.", {"path": "string", "content": "string"}),
    "edit_file": ("Replace exactly one occurrence of old_text in a file.",
                  {"path": "string", "old_text": "string", "new_text": "string"}),
    "run_command": ("Run a shell command in the workspace; commands require user approval.",
                    {"command": "string"}),
}
SPECS = [{"type": "function", "function": {"name": name, "description": desc,
          "parameters": {"type": "object", "properties": {k: {"type": v} for k, v in params.items()},
                         "required": list(params), "additionalProperties": False}}}
         for name, (desc, params) in DEFINITIONS.items()]

EXTRA = {
    "glob": ("Find workspace files with glob patterns; requires rg.",
             {"pattern": {"type": "string"}, "path": {"type": "string"}}, ["pattern"]),
    "grep": ("Search workspace text using ripgrep regular expressions; requires rg.",
             {"pattern": {"type": "string"}, "path": {"type": "string"},
              "glob": {"type": "string"}, "ignore_case": {"type": "boolean"}}, ["pattern"]),
    "skill": ("Load an enabled desktop custom skill by name or folder ID.",
              {"name": {"type": "string"}}, ["name"]),
    "memory_read": ("Read global/current-role/project memory index, or full entries by IDs.",
                    {"ids": {"type": "array", "items": {"type": "string"}}}, []),
    "memory_write": ("Create or update desktop memory. Requires approval. Never store secrets.",
                     {k: {"type": "string"} for k in ("id", "scope", "type", "title", "body")}, []),
    "memory_delete": ("Delete a desktop memory entry by ID. Requires approval.",
                      {"id": {"type": "string"}}, ["id"]),
}


class Tools:
    def __init__(self, workspace, approve, command_timeout=60, extensions=None):
        self.workspace, self.approve, self.command_timeout = workspace, approve, command_timeout
        self.extensions = extensions
        self.mcp = None
        self.subagents = None
        self.session = None
        self.checkpoint_owner = None
        self.browser = None
        self.members = None
        self.ask_user = None

    def specs(self):
        from deva_cli.capabilities.browser import SPEC as BROWSER_SPEC
        from deva_cli.capabilities.interaction import SPEC as ASK_SPEC
        return SPECS + ([ASK_SPEC] if self.ask_user else []) + (self.members.specs if self.members else []) + ([BROWSER_SPEC] if self.browser else []) + (self.subagents.specs if self.subagents else []) + (self.mcp.specs if self.mcp else []) + [{"type": "function", "function": {"name": name, "description": desc,
                        "parameters": {"type": "object", "properties": properties,
                                       "required": required, "additionalProperties": False}}}
                       for name, (desc, properties, required) in EXTRA.items()
                       if self.extra_enabled(name)]

    def extra_enabled(self, name):
        if name in ("glob", "grep"):
            return True
        if name in ("memory_write", "memory_delete"):
            return bool(self.extensions and self.extensions.allow_memory_write)
        return bool(self.extensions)

    def path(self, value, read=False):
        path = (self.workspace / value).resolve()
        if read and self.extensions and any(path.is_relative_to(root) for root in self.extensions.read_roots):
            return path
        if not path.is_relative_to(self.workspace):
            raise ValueError("path is outside workspace")
        return path

    def execute(self, name, arguments, call_id=None):
        try:
            if name == "ask_user" and self.ask_user:
                from deva_cli.capabilities.interaction import ask
                return ask(self.ask_user, arguments)
            if self.browser and name == "browser":
                return self.browser.execute(arguments)
            if self.members and name in self.members.names:
                return self.members.execute(name, arguments, call_id)
            if self.subagents and name in ("run_subagent", "send_to_subagent", "subagent_status", "stop_subagent"):
                return self.subagents.execute(name, arguments, call_id)
            if self.mcp and name in self.mcp.routes:
                return self.mcp.call(name, arguments)
            if name in EXTRA:
                result = self.execute_extra(name, arguments)
                return result[:24000] + ("\n[output truncated]" if len(result) > 24000 else "")
            if name not in DEFINITIONS:
                raise ValueError("unknown tool: " + name)
            args = json.loads(arguments)
            expected = DEFINITIONS[name][1]
            if (not isinstance(args, dict) or set(args) != set(expected)
                    or any(not isinstance(v, str) for v in args.values())):
                raise ValueError("arguments must match the tool schema")
            if name in ("write_file", "edit_file", "run_command") and not self.approve(name, args):
                return "Denied by user; do not retry without new authorization."
            if name in ("write_file", "edit_file"):
                from deva_cli.infrastructure.persistence.storage import file_lock
                with file_lock(self.path(args["path"])):
                    result = self.dispatch(name, args, call_id)
            else:
                result = self.dispatch(name, args, call_id)
            return result[:24000] + ("\n[output truncated]" if len(result) > 24000 else "")
        except (ValueError, OSError, TypeError, RuntimeError, KeyError) as exc:
            return "Tool error: " + str(exc)

    def dispatch(self, name, args, call_id=None):
        if name == "run_command":
            return self.command(args["command"])
        path = self.path(args["path"], read=name in ("read_file", "list_dir"))
        if name == "list_dir":
            return "\n".join(p.name + ("/" if p.is_dir() else "") for p in sorted(path.iterdir()))
        if name == "read_file":
            with path.open(encoding="utf-8") as handle:
                return handle.read(24001)
        if name == "write_file":
            content = args["content"]
        else:
            content = path.read_text(encoding="utf-8")
            old = args["old_text"]
            if not old or content.count(old) != 1:
                raise ValueError("old_text must match exactly once")
            content = content.replace(old, args["new_text"], 1)
        if self.session:
            from deva_cli.infrastructure.persistence.checkpoints import write_file
            write_file(self.session, path, content, self.checkpoint_owner or call_id)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        return "Saved " + str(path.relative_to(self.workspace))

    def execute_extra(self, name, arguments):
        if not self.extra_enabled(name):
            raise ValueError("tool not enabled: " + name)
        args = json.loads(arguments)
        _, properties, required = EXTRA[name]
        if not isinstance(args, dict) or set(args) - set(properties) or not set(required) <= set(args):
            raise ValueError("arguments must match the tool schema")
        for key, value in args.items():
            kind = properties[key]["type"]
            if ((kind == "string" and not isinstance(value, str))
                    or (kind == "boolean" and not isinstance(value, bool))
                    or (kind == "array" and (not isinstance(value, list) or any(not isinstance(v, str) for v in value)))):
                raise ValueError("invalid argument type: " + key)
        if name in ("glob", "grep"):
            return search(self.workspace, name, args)
        if not self.extensions:
            raise ValueError("desktop extensions require --deva-home")
        if name == "skill":
            return self.extensions.load_skill(args["name"])
        if name in ("memory_write", "memory_delete"):
            if not self.approve(name, args):
                return "Denied by user; memory unchanged."
            return json.dumps(mutate_memory(self.extensions, args, delete=name == "memory_delete"), ensure_ascii=False)
        return self.extensions.memory_read(args.get("ids"))

    def command(self, command):
        process = subprocess.Popen(command, shell=True, cwd=self.workspace,
                                   stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, start_new_session=os.name == "posix")
        try:
            deadline = time.monotonic() + self.command_timeout
            while True:
                cancelled = getattr(self, "cancelled", None)
                if cancelled and cancelled.is_set():
                    raise subprocess.TimeoutExpired(command, self.command_timeout)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(command, self.command_timeout)
                try:
                    output, _ = process.communicate(timeout=min(0.2, remaining))
                    break
                except subprocess.TimeoutExpired:
                    continue
            return f"Exit code: {process.returncode}\n" + output.decode("utf-8", errors="replace")
        except (subprocess.TimeoutExpired, KeyboardInterrupt):
            if os.name == "posix":
                os.killpg(process.pid, signal.SIGKILL)
            else:
                process.kill()
            process.communicate()
            raise
