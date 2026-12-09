"""Journaled file-tool writes and conflict-checked file-only rollback."""
import base64
import hashlib
import stat
import time

from deva_cli.infrastructure.persistence.storage import atomic_bytes, read_bytes

MAX_BYTES = 5 * 1024 * 1024


def digest(raw):
    return hashlib.sha256(raw).hexdigest() if raw is not None else None


def checked_path(session, relative):
    path = session.workspace / relative
    if path.resolve() != path or not path.resolve().is_relative_to(session.workspace):
        raise ValueError("checkpoint path changed or uses a symlink")
    if path.exists() and (not path.is_file() or path.stat().st_nlink != 1):
        raise ValueError("checkpoint path must be a regular file without hard links")
    if path.is_relative_to(session.workspace / ".deva" / "cli"):
        raise ValueError("file tools cannot modify CLI session data")
    return path


def write_file(session, path, content, call_id):
    if not call_id:
        raise ValueError("checkpoint write requires a tool call ID")
    relative = str(path.relative_to(session.workspace))
    path = checked_path(session, relative)
    before = read_bytes(path)
    after = content.encode("utf-8")
    if before == after:
        return
    if before is not None and len(before) > MAX_BYTES:
        raise ValueError("file exceeds 5 MiB checkpoint limit; no changes written")
    mode = stat.S_IMODE(path.stat().st_mode) if before is not None else 0o600
    record = {"call_id": call_id, "path": relative, "before":
              base64.b64encode(before).decode() if before is not None else None,
              "before_hash": digest(before), "after_hash": digest(after), "mode": mode, "status": "pending",
              "at": time.time_ns()}
    session.checkpoints.append(record)
    session.save()  # Persist intent before the file side effect.
    checked_path(session, relative)
    if read_bytes(path) != before:
        raise RuntimeError("file changed before write; no changes written")
    atomic_bytes(path, after, mode)
    record["status"] = "written"
    session.save()


def plan_rollback(session, call_id):
    first = next((i for i, r in enumerate(session.checkpoints) if r["call_id"] == call_id), None)
    if first is None:
        raise ValueError("checkpoint tool call ID not found")
    records = session.checkpoints[first:]
    groups = {}
    for record in records:
        if record["status"] != "restored":
            groups.setdefault(record["path"], []).append(record)
    result = []
    for relative, changes in groups.items():
        path = checked_path(session, relative)
        before = changes[0]["before"]
        target = base64.b64decode(before, validate=True) if before is not None else None
        if digest(target) != changes[0]["before_hash"]:
            raise ValueError("checkpoint backup is corrupt")
        current = read_bytes(path)
        latest = changes[-1]
        known = {latest["after_hash"]}
        if latest["status"] == "pending":
            known.add(latest["before_hash"])
        if any(r.get("rollback_pending") for r in changes):
            known.add(digest(target))
        status = "ready" if digest(current) in known else "conflict"
        result.append({"path": relative, "status": status, "action": "delete" if target is None else "restore",
                       "current": current, "target": target, "records": changes})
    return result


def public_plan(plan):
    return [{k: row[k] for k in ("path", "status", "action")} for row in plan]


def rollback_files(session, call_id, approve):
    with session.turn_lock():
        plan = plan_rollback(session, call_id)
        if any(item["status"] == "conflict" for item in plan):
            raise ValueError("rollback conflict: " + ", ".join(i["path"] for i in plan if i["status"] == "conflict"))
        if not plan:
            return {"restored": [], "note": "already restored"}
        if not approve("rollback_files", {"files": public_plan(plan),
                        "note": "File tools only; shell/MCP effects and conversation history are not rolled back."}):
            raise ValueError("rollback denied; files unchanged")
        for item in plan:
            path = checked_path(session, item["path"])
            if read_bytes(path) != item["current"]:
                raise RuntimeError("file changed after rollback preview: " + item["path"])
        for item in plan:
            for record in item["records"]:
                record["rollback_pending"] = True
        session.save()
        restored = []
        for item in plan:
            path = checked_path(session, item["path"])
            if read_bytes(path) != item["current"]:
                raise RuntimeError("file changed during rollback: " + item["path"])
            if item["target"] is None:
                path.unlink(missing_ok=True)
            else:
                atomic_bytes(path, item["target"], item["records"][0]["mode"])
            for record in item["records"]:
                record["status"] = "restored"
                record.pop("rollback_pending", None)
            session.save()
            restored.append(item["path"])
        session.messages.append({"role": "user", "content": (
            "[CLI file rollback] Restored file-tool changes: " + ", ".join(restored) +
            ". Earlier conversation describes the state before this rollback. Inspect files before continuing; "
            "shell and MCP side effects were not reverted.")})
        session.save()
        return {"restored": restored, "note": "Conversation history and shell/MCP side effects were not rolled back."}
