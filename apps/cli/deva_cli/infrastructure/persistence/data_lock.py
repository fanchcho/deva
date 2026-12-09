"""Shared desktop/CLI writer gate. Atomic mkdir, token ownership, no stale-lock stealing."""
from contextlib import contextmanager
from functools import wraps
import json
import os
from pathlib import Path
import socket
from threading import RLock
from uuid import uuid4

from deva_cli.infrastructure.persistence.storage import atomic_json

_guard = RLock()
_held = {}


@contextmanager
def data_home_lock(home):
    root = Path(home).resolve(strict=True)
    directory = root / ".deva-writer-lock"
    # Serialize threads as well as supporting nested task -> CLI -> sync operations.
    with _guard:
        key = (os.getpid(), str(root))
        if key in _held:
            yield
            return
        try:
            directory.mkdir()
        except FileExistsError:
            raise RuntimeError(f"desktop data directory busy or unreleased lock: {directory}; close its writer first") from None
        owner = directory / "owner.json"
        token = uuid4().hex
        atomic_json(owner, {"version": 1, "token": token, "pid": os.getpid(),
                            "host": socket.gethostname(), "runtime": "python-cli"})
        _held[key] = token
        try:
            yield
        finally:
            del _held[key]
            if json.loads(owner.read_text())["token"] != token:
                raise RuntimeError("desktop data lock ownership changed; lock retained")
            owner.unlink()
            directory.rmdir()


def desktop_writer(function):
    @wraps(function)
    def locked(desktop, *args, **kwargs):
        with data_home_lock(desktop.home):
            return function(desktop, *args, **kwargs)
    return locked
