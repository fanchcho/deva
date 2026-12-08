"""The first CLI tool set uses the desktop's established tool names."""
import json
import os
import signal
import subprocess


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


class Tools:
    def __init__(self, workspace, approve, command_timeout=60):
        self.workspace, self.approve, self.command_timeout = workspace, approve, command_timeout

    def path(self, value):
        path = (self.workspace / value).resolve()
        if not path.is_relative_to(self.workspace):
            raise ValueError("path is outside workspace")
        return path

    def execute(self, name, arguments):
        try:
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
        path = self.path(args["path"])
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
