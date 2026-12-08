"""Atomic JSON writes and advisory locks shared by Python CLI writers."""
from contextlib import contextmanager
import json
import os
from uuid import uuid4


@contextmanager
def file_lock(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_name(path.name + ".lock")
    if lock_path.is_symlink():
        raise ValueError("lock path must not be a symlink")
    with lock_path.open("a+b") as handle:
        try:
            if os.name == "posix":
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            elif os.name == "nt":
                import msvcrt
                if handle.tell() == 0:
                    handle.write(b"\0")
                    handle.flush()
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                raise RuntimeError("file locking unsupported on this platform")
        except OSError:
            raise RuntimeError("data is busy in another CLI process: " + str(path)) from None
        try:
            yield
        finally:
            if os.name == "posix":
                fcntl.flock(handle, fcntl.LOCK_UN)
            elif os.name == "nt":
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


def atomic_json(path, value):
    raw = json.dumps(value, ensure_ascii=False, indent=2).encode("utf-8")
    atomic_bytes(path, raw, 0o600)
    return raw


def atomic_bytes(path, raw, mode=0o600):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + uuid4().hex + ".tmp")
    try:
        with temporary.open("xb") as handle:
            os.chmod(temporary, mode)
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return raw


def read_bytes(path):
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None
