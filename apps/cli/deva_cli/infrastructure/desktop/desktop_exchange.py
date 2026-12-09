"""Bidirectional session exchange, with explicit conflict detection and recoverable exports."""
import json
import time

from deva_cli.infrastructure.persistence.data_lock import desktop_writer
from deva_cli.infrastructure.desktop.desktop import convert_messages, import_chat
from deva_cli.infrastructure.desktop.desktop_sync import digest, messages_digest, desktop_messages, sync_session, update_index
from deva_cli.infrastructure.persistence.session import Session
from deva_cli.infrastructure.persistence.storage import atomic_json, file_lock, read_bytes
from deva_cli.infrastructure.desktop.collaboration_store import portable_members, share_members, merge_member_locations


@desktop_writer
def refresh_session(desktop, session):
    origin = session.desktop_origin
    if not origin or origin["home"] != str(desktop.home):
        raise ValueError("refresh requires the original desktop directory")
    if origin.get("sync_pending"):
        raise ValueError("finish interrupted desktop sync before refreshing")
    with session.turn_lock():
        data = desktop.chat(origin["id"])
        path = desktop.home / "data/chats" / (origin["id"] + ".json")
        raw = path.read_bytes()
        if json.loads(raw) != data:
            raise ValueError("desktop changed during refresh")
        if digest(raw) == origin["source_digest"]:
            return {"id": origin["id"], "refreshed": False}
        count = origin["synced_count"]
        if messages_digest(session.messages[:count]) != origin["prefix_digest"]:
            raise ValueError("previously synchronized CLI history was modified")
        remote = convert_messages(data["messages"], desktop)
        # Both sides may append to the same baseline. Never silently order diverged turns.
        members_changed = messages_digest(portable_members(session.members)) != origin.get("members_digest", messages_digest([]))
        if members_changed and messages_digest(data.get("members", [])) != origin.get("members_digest", messages_digest([])):
            raise ValueError("desktop and CLI both changed members; resolve conflict")
        if len(session.messages) != count:
            if messages_digest(remote) != origin["prefix_digest"]:
                raise ValueError("desktop and CLI both changed; preserve both histories and resolve conflict")
            origin.update(source_digest=digest(raw), model=data.get("model"))
        else:
            candidate = Session(session.workspace)
            import_chat(desktop, origin["id"], candidate, member=bool(session.subagent))
            session.messages, session.desktop_origin = candidate.messages, candidate.desktop_origin
            session.persona = candidate.persona
            if not members_changed:
                session.members = merge_member_locations(candidate.members, session.members)
            session.context = None
        session.save()
        return {"id": origin["id"], "refreshed": True}


@desktop_writer
def export_session(desktop, session, offline=False):
    if not offline:
        raise ValueError("export requires --desktop-write-offline")
    if session.desktop_origin:
        return sync_session(desktop, session, offline)
    if session.subagent and session.subagent.get("agent") != "member":
        raise ValueError("export child sessions with their parent")
    path = desktop.home / "data/chats" / (session.id + ".json")
    if not path.resolve().is_relative_to(desktop.home):
        raise ValueError("desktop chat path escapes DEVA_HOME")
    with session.turn_lock(), file_lock(path):
        now = int(time.time() * 1000)
        target = {"id": session.id, "title": "CLI conversation", "createdAt": now, "updatedAt": now,
                  "focusRoot": str(session.workspace), "messages": desktop_messages(session.messages)}
        if session.persona:
            target.update(personaId=session.persona["id"], model=session.persona.get("model"))
        if session.desktop_model:
            target["model"] = session.desktop_model
        if session.members:
            target["members"] = portable_members(session.members)
        if session.subagent:
            target["parentId"] = session.subagent["desktop_parent"]
        # Persist an intent before creating the desktop file; reruns use the same ID and target.
        pending = session.export_pending
        if pending:
            if pending["home"] != str(desktop.home) or pending["prefix_digest"] != messages_digest(session.messages):
                raise ValueError("interrupted export target or CLI history changed")
            target = pending["target"]
        elif path.exists():
            raise ValueError("desktop already has this session ID; no overwrite performed")
        else:
            session.export_pending = {"home": str(desktop.home), "target": target,
                                      "prefix_digest": messages_digest(session.messages)}
            session.save()
        current = read_bytes(path)
        if current is not None and json.loads(current) != target:
            raise ValueError("desktop changed during interrupted export")
        raw = current if current is not None else atomic_json(path, target)
        update_index(desktop, target)
        session.desktop_origin = {"home": str(desktop.home), "id": session.id, "model": target.get("model"),
                                  "source_digest": digest(raw), "synced_count": len(session.messages),
                                  "prefix_digest": messages_digest(session.messages),
                                  "members_digest": messages_digest(target.get("members", []))}
        session.export_pending = None
        session.save()
        return {"id": session.id, "exported": True}


def exchange_session(desktop, session, offline=False):
    share_members(desktop, session, offline)
    if getattr(desktop, "live", False):
        from deva_cli.infrastructure.desktop.desktop_live import live_exchange
        result = live_exchange(desktop, session)
    elif not offline:
        raise ValueError("exchange requires --desktop-write-offline")
    elif not session.desktop_origin:
        result = export_session(desktop, session, offline)
    else:
        if session.desktop_origin.get("sync_pending"):
            sync_session(desktop, session, offline)
        refreshed = refresh_session(desktop, session)
        result = {**refreshed, **sync_session(desktop, session, offline)}
    from deva_cli.infrastructure.desktop.subagent_exchange import share_subagents
    share_subagents(desktop, session, offline)
    return result
