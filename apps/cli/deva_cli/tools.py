"""The first CLI tool set uses the desktop's established tool names."""
import json
import os
import signal
import subprocess
from .search import search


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
}


class Tools:
    def __init__(self, workspace, approve, command_timeout=60, extensions=None):
        self.workspace, self.approve, self.command_timeout = workspace, approve, command_timeout
        self.extensions = extensions

    def specs(self):
        return SPECS + [{"type": "function", "function": {"name": name, "description": desc,
                        "parameters": {"type": "object", "properties": properties,
                                       "required": required, "additionalProperties": False}}}
                       for name, (desc, properties, required) in EXTRA.items()
                       if name in ("glob", "grep") or self.extensions]

    def path(self, value, read=False):
        path = (self.workspace / value).resolve()
        if read and self.extensions and any(path.is_relative_to(root) for root in self.extensions.read_roots):
            return path
        if not path.is_relative_to(self.workspace):
            raise ValueError("path is outside workspace")
        return path

    def execute(self, name, arguments):
        try:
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
            result = self.dispatch(name, args)
            return result[:24000] + ("\n[output truncated]" if len(result) > 24000 else "")
        except (ValueError, OSError, TypeError) as exc:
            return "Tool error: " + str(exc)

    def dispatch(self, name, args):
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
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return "Saved " + str(path.relative_to(self.workspace))

    def execute_extra(self, name, arguments):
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
        return self.extensions.memory_read(args.get("ids"))

    def command(self, command):
        process = subprocess.Popen(command, shell=True, cwd=self.workspace,
                                   stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, start_new_session=os.name == "posix")
        try:
            output, _ = process.communicate(timeout=self.command_timeout)
            return f"Exit code: {process.returncode}\n" + output.decode("utf-8", errors="replace")
        except (subprocess.TimeoutExpired, KeyboardInterrupt):
            if os.name == "posix":
                os.killpg(process.pid, signal.SIGKILL)
            else:
                process.kill()
            process.communicate()
            raise
