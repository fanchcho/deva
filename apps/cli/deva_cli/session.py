"""Workspace-local, atomically saved sessions."""
import json
import os
from pathlib import Path
import re
from uuid import uuid4


class Session:
    def __init__(self, workspace, session_id=None):
        self.workspace = Path(workspace).resolve(strict=True)
        if not self.workspace.is_dir():
            raise ValueError("workspace must be a directory")
        self.id = session_id or uuid4().hex
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", self.id):
            raise ValueError("invalid session ID")
        self.path = self.workspace / ".deva" / "cli" / "sessions" / (self.id + ".json")
        if not self.path.resolve().is_relative_to(self.workspace):
            raise ValueError("session directory escapes workspace")
        self.messages = []
        self.desktop_origin = None
        self.persona = None
        if session_id:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if data.get("version") != 1 or data.get("workspace") != str(self.workspace):
                raise ValueError("incompatible session or workspace")
            self.messages = data["messages"]
            self.desktop_origin = data.get("desktop_origin")
            self.persona = data.get("persona")
            if not isinstance(self.messages, list):
                raise ValueError("invalid session messages")
            self.repair_pending()

    def repair_pending(self):
        """Never replay a command whose completion was interrupted or uncertain."""
        pending = {}
        for message in self.messages:
            if message["role"] == "assistant":
                for call in message.get("tool_calls") or []:
                    pending[call["id"]] = call
            elif message["role"] == "tool":
                pending.pop(message["tool_call_id"], None)
        for call_id in pending:
            self.messages.append({"role": "tool", "tool_call_id": call_id,
                                  "content": "Interrupted; execution outcome unknown. Inspect state before retrying."})

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix("." + uuid4().hex + ".tmp")
        try:
            with temporary.open("x", encoding="utf-8") as handle:
                os.chmod(temporary, 0o600)
                json.dump({"version": 1, "workspace": str(self.workspace),
                           "messages": self.messages, "desktop_origin": self.desktop_origin,
                           "persona": self.persona},
                          handle, ensure_ascii=False, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.path)
        finally:
            temporary.unlink(missing_ok=True)
