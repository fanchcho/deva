"""Read/write desktop subagent records, preserving independent history and tool scope."""
from copy import deepcopy
from contextlib import nullcontext
import json
import hashlib
import re
import time

from deva_cli.infrastructure.persistence.data_lock import data_home_lock
from deva_cli.infrastructure.desktop.desktop import convert_messages
from deva_cli.infrastructure.desktop.desktop_sync import desktop_messages, messages_digest
from deva_cli.infrastructure.persistence.session import Session
from deva_cli.infrastructure.persistence.storage import atomic_json, file_lock, read_bytes


def location(desktop, parent_id, ident):
    if any(not re.fullmatch(r"[A-Za-z0-9_-]{1,120}", v) for v in (parent_id, ident)):
        raise ValueError("invalid subagent ID")
    path = desktop.home / "data/subagents" / parent_id / (ident + ".json")
    if not path.resolve().is_relative_to(desktop.home):
        raise ValueError("subagent path escapes DEVA_HOME")
    return path


def snapshot(desktop, parent_id, ident):
    if getattr(desktop, "live", False):
        return desktop.call("subagent_read", sessionId=parent_id, id=ident)
    path = location(desktop, parent_id, ident)
    raw = read_bytes(path)
    if raw is None:
        return None
    value = json.loads(raw)
    return {"data": value, "revision": messages_digest(value)}


def import_subagent(manager, ident):
    extensions = manager.tools.extensions
    origin = manager.parent.desktop_origin
    if not extensions or not origin:
        raise FileNotFoundError("subagent not found in this CLI parent")
    desktop = extensions.desktop
    local_id = "sub-" + hashlib.sha256((manager.parent.id + ":desktop:" + ident).encode()).hexdigest()[:24]
    local_path = manager.parent.path.with_name(local_id + ".json")
    if local_path.exists():
        return Session(manager.parent.workspace, local_id)
    value = snapshot(desktop, origin["id"], ident)
    if not value:
        raise ValueError("desktop subagent not found")
    data = value["data"]
    child = Session(manager.parent.workspace)
    child.id, child.path = local_id, local_path
    if child.path.exists():
        raise ValueError("CLI session ID conflict")
    child.messages = convert_messages(data["messages"], desktop)
    child.subagent = {"parent": manager.parent.id, "agent": data["agent"].lower(),
        "description": data["description"], "origin_tool_id": data["originToolId"], "tool_ids": data["toolIds"],
        "system": data["system"], "tools": [s["name"] for s in data["tools"]], "desktop_tools": data["tools"],
        "desktop_origin": {"home": str(desktop.home), "sessionId": origin["id"], "id": ident, "revision": value["revision"],
                           "messages_digest": messages_digest(child.messages), "count": len(child.messages)}}
    child.repair_pending()
    child.save()
    return child


def refresh_subagent(manager, child):
    origin = child.subagent.get("desktop_origin")
    if not origin:
        return
    desktop = manager.tools.extensions.desktop if manager.tools.extensions else None
    if not desktop or str(desktop.home) != origin["home"]:
        raise ValueError("desktop subagent requires its original data directory")
    current = snapshot(desktop, origin["sessionId"], origin.get("id", child.id))
    if not current:
        raise ValueError("desktop subagent was removed")
    if current["revision"] != origin["revision"]:
        if messages_digest(child.messages) != origin.get("messages_digest"):
            raise ValueError("desktop and CLI both changed subagent history")
        data = current["data"]
        child.messages = convert_messages(data["messages"], desktop)
        child.context = None
        child.subagent.update(system=data["system"], tools=[s["name"] for s in data["tools"]],
                              desktop_tools=data["tools"], tool_ids=data["toolIds"])
        origin.update(revision=current["revision"], messages_digest=messages_digest(child.messages), count=len(child.messages))
        child.repair_pending()
        child.save()


def share_subagents(desktop, parent, offline):
    if not parent.desktop_origin:
        return
    parent_id = parent.desktop_origin["id"]
    for path in sorted(parent.path.parent.glob("sub-*.json")):
        child = Session(parent.workspace, path.stem)
        meta = child.subagent
        if not meta or meta["parent"] != parent.id or meta.get("agent") == "member":
            continue
        if parent.jobs.get(child.id, {}).get("status") in ("queued", "running", "cancelling"):
            raise ValueError("wait for active subagents before sharing conversation")
        live = getattr(desktop, "live", False)
        if not live and not offline:
            raise ValueError("subagent exchange requires offline write mode")
        with nullcontext() if live else data_home_lock(desktop.home):
            with child.turn_lock():
                origin = meta.get("desktop_origin")
                desktop_id = (origin or {}).get("id", child.id)
                current = snapshot(desktop, parent_id, desktop_id)
                pending = meta.get("exchange_pending")
                revision = current["revision"] if current else None
                baseline = origin.get("revision") if origin else None
                if current and origin and revision != baseline and not pending and messages_digest(child.messages) == origin.get("messages_digest"):
                    data = current["data"]
                    child.messages = convert_messages(data["messages"], desktop)
                    child.context = None
                    meta.update(system=data["system"], tools=[s["name"] for s in data["tools"]], desktop_tools=data["tools"], tool_ids=data["toolIds"])
                    origin.update(revision=revision, messages_digest=messages_digest(child.messages), count=len(child.messages))
                    child.repair_pending()
                    child.save()
                    continue
                original = deepcopy(current["data"]) if current else {}
                messages = desktop_messages(child.messages)
                if current and origin and "count" in origin:
                    count = origin["count"]
                    if messages_digest(child.messages[:count]) != origin["messages_digest"]:
                        raise ValueError("previously synchronized subagent history was modified")
                    messages = original["messages"] + messages[count:]
                target = {**original, "id": desktop_id, "sessionId": parent_id,
                    "agent": meta["agent"].capitalize() if meta["agent"] != "fork" else "fork",
                    "description": meta.get("description", ""), "originToolId": meta["origin_tool_id"],
                    "toolIds": meta.get("tool_ids", [meta["origin_tool_id"]]), "workspaceRoot": str(child.workspace),
                    "system": meta["system"], "tools": meta.get("desktop_tools", []),
                    "messages": messages,
                    "createdAt": original.get("createdAt", int(time.time() * 1000)), "updatedAt": int(time.time() * 1000)}
                if pending:
                    if pending["home"] != str(desktop.home) or pending["messages"] != messages_digest(child.messages):
                        raise ValueError("interrupted subagent exchange changed")
                    target, baseline = pending["target"], pending["revision"]
                elif current and (not origin or origin["home"] != str(desktop.home) or revision != baseline):
                    raise ValueError("desktop subagent changed; preserve both histories")
                elif current and {k: v for k, v in target.items() if k != "updatedAt"} == {k: v for k, v in original.items() if k != "updatedAt"}:
                    continue
                if not pending:
                    meta["exchange_pending"] = {"home": str(desktop.home), "target": target,
                                                "revision": baseline, "messages": messages_digest(child.messages)}
                    child.save()
                if live:
                    saved = desktop.call("subagent_write", record=target, revision=baseline)
                else:
                    dest = location(desktop, parent_id, desktop_id)
                    with file_lock(dest):
                        if current and revision != baseline and current["data"] != target:
                            raise ValueError("desktop subagent changed during interrupted exchange")
                        atomic_json(dest, target)
                        index = dest.parent / "_index.json"
                        rows = json.loads(read_bytes(index) or b"[]")
                        row = {k: target[k] for k in ("id", "agent", "description", "toolIds", "updatedAt")}
                        atomic_json(index, [r for r in rows if r["id"] != desktop_id] + [row])
                    saved = {"data": target, "revision": messages_digest(target)}
                meta["desktop_origin"] = {"home": str(desktop.home), "sessionId": parent_id, "id": desktop_id, "revision": saved["revision"],
                                          "messages_digest": messages_digest(child.messages), "count": len(child.messages)}
                meta.pop("exchange_pending", None)
                child.save()
