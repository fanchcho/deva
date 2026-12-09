"""Workspace-local, atomically saved sessions."""
import json
from contextlib import contextmanager
from pathlib import Path
import re
from uuid import uuid4
from deva_cli.infrastructure.persistence.storage import atomic_json, file_lock, read_bytes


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
        self.subagent = None
        self.context = None
        self.checkpoints = []
        self.export_pending = None
        self.jobs = {}
        self.members = []
        self.desktop_model = None
        self._locked = False
        self._revision = read_bytes(self.path)
        if session_id:
            if self._revision is None:
                raise FileNotFoundError(self.path)
            data = json.loads(self._revision)
            if data.get("version") != 1 or data.get("workspace") != str(self.workspace):
                raise ValueError("incompatible session or workspace")
            self.messages = data["messages"]
            self.desktop_origin = data.get("desktop_origin")
            self.persona = data.get("persona")
            self.subagent = data.get("subagent")
            self.context = data.get("context")
            self.checkpoints = data.get("checkpoints", [])
            self.export_pending = data.get("export_pending")
            self.jobs = data.get("jobs", {})
            self.members = data.get("members", [])
            self.desktop_model = data.get("desktop_model")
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

    def assert_current(self):
        if read_bytes(self.path) != self._revision:
            raise RuntimeError("session changed on disk; resume again before continuing")

    @contextmanager
    def turn_lock(self):
        if self._locked:
            raise RuntimeError("session already has an active turn")
        with file_lock(self.path):
            self.assert_current()
            self._locked = True
            try:
                yield
            finally:
                self._locked = False

    def save(self):
        if not self._locked:
            with self.turn_lock():
                self.save()
            return
        self.assert_current()
        self._revision = atomic_json(self.path, {
            "version": 1, "workspace": str(self.workspace), "messages": self.messages,
            "desktop_origin": self.desktop_origin, "persona": self.persona, "subagent": self.subagent,
            "context": self.context, "checkpoints": self.checkpoints, "export_pending": self.export_pending,
            "jobs": self.jobs, "members": self.members, "desktop_model": self.desktop_model})
