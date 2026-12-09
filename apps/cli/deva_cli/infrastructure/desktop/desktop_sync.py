"""Offline, append-only synchronization back to the imported desktop session."""
import hashlib
import json
import re
import time
from copy import deepcopy

from deva_cli.infrastructure.persistence.storage import atomic_json, file_lock, read_bytes
from deva_cli.infrastructure.persistence.data_lock import desktop_writer
from deva_cli.infrastructure.desktop.collaboration_store import portable_members


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def messages_digest(messages):
    return digest(json.dumps(messages, ensure_ascii=False, sort_keys=True).encode())


def desktop_messages(messages):
    result, pending, seen = [], set(), set()
    for message in messages:
        role = message["role"]
        if role == "tool":
            ident = message["tool_call_id"]
            if ident not in pending:
                raise ValueError("orphan or duplicate tool result")
            pending.remove(ident)
            result.append({"role": "user", "content": [{"type": "tool_result", "toolUseId": ident,
                                                        "content": message["content"]}]})
            continue
        if pending:
            raise ValueError("tool results must precede next message")
        if role not in ("user", "assistant"):
            raise ValueError("unsupported message role")
        content = message.get("content")
        calls = message.get("tool_calls") or []
        if isinstance(content, list) and role == "user" and not calls:
            from deva_cli.core.attachments import binary_part
            blocks = []
            for part in content:
                if part.get("type") == "text" and isinstance(part.get("text"), str):
                    blocks.append({"type": "text", "text": part["text"]})
                else:
                    blocks.append(binary_part(part))
            result.append({"role": "user", "content": blocks})
            continue
        if content is not None and not isinstance(content, str):
            raise ValueError("unsupported message content for synchronization")
        if calls:
            if role != "assistant":
                raise ValueError("tool calls require assistant role")
            parts = [{"type": "text", "text": content}] if content else []
            for call in calls:
                ident = call["id"]
                if ident in seen:
                    raise ValueError("duplicate tool ID")
                seen.add(ident)
                pending.add(ident)
                part = {"type": "tool_use", "id": ident, "name": call["function"]["name"],
                        "input": json.loads(call["function"]["arguments"])}
                extra = call.get("extra_content")
                if extra:
                    signature = extra.get("google", {}).get("thought_signature")
                    if not isinstance(signature, str) or extra != {"google": {"thought_signature": signature}}:
                        raise ValueError("unsupported tool signature metadata")
                    part["signature"] = signature
                parts.append(part)
            result.append({"role": role, "content": parts})
        elif content is not None:
            result.append({"role": role, "content": content})
        else:
            raise ValueError("message has neither content nor tool calls")
        if role == "assistant" and (message.get("_native") or message.get("reasoning_content")):
            # Desktop keeps its common model view; private state survives a CLI round trip.
            # A desktop edit invalidates the saved view, so stale signatures cannot override edited text.
            result[-1]["cliState"] = {"content": deepcopy(result[-1]["content"]),
                                     **{k: deepcopy(message[k]) for k in ("_native", "reasoning_content") if k in message}}
    if pending:
        raise ValueError("cannot sync incomplete tool results")
    return result


def update_index(desktop, source):
    path = desktop.home / "data/chats/_index.json"
    if not path.resolve().is_relative_to(desktop.home):
        raise ValueError("index path escapes DEVA_HOME")
    raw = read_bytes(path)
    if raw is None:
        keys = ("id", "title", "createdAt", "updatedAt", "personaId", "focusRoot", "model", "effort", "archived", "members", "parentId")
        rows = [{k: v for k, v in desktop.chat(row["id"]).items() if k in keys} for row in desktop.sessions()]
    else:
        rows = json.loads(raw)
        if not isinstance(rows, list) or any(not isinstance(r, dict) or "id" not in r for r in rows):
            raise ValueError("invalid desktop index; repair it before sync")
    keys = ("id", "title", "createdAt", "updatedAt", "personaId", "focusRoot", "model",
            "effort", "archived", "members", "parentId")
    meta = {k: source[k] for k in keys if k in source}
    meta.setdefault("focusRoot", None)
    rows = [{**r, **meta} if r["id"] == source["id"] else r for r in rows]
    if not any(r["id"] == source["id"] for r in rows):
        rows.append(meta)
    atomic_json(path, rows)


@desktop_writer
def sync_session(desktop, session, offline=False):
    if not offline:
        raise ValueError("sync requires --desktop-write-offline; close desktop writers first")
    origin = session.desktop_origin
    if not origin or origin.get("home") != str(desktop.home):
        raise ValueError("sync requires the original imported desktop data directory")
    ident = origin["id"]
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,120}", ident):
        raise ValueError("invalid desktop session ID")
    path = (desktop.home / "data/chats" / (ident + ".json")).resolve(strict=True)
    if not path.is_relative_to(desktop.home):
        raise ValueError("desktop session path escapes DEVA_HOME")
    index = desktop.home / "data/chats/_index.json"
    if not index.resolve().is_relative_to(desktop.home):
        raise ValueError("index path escapes DEVA_HOME")
    with session.turn_lock(), file_lock(index), file_lock(path):
        count = origin.get("synced_count")
        if not isinstance(count, int) or count < 0 or count > len(session.messages):
            raise ValueError("import lacks sync baseline; re-import the desktop session")
        if messages_digest(session.messages[:count]) != origin.get("prefix_digest"):
            raise ValueError("previously synchronized CLI history was modified")
        pending = origin.get("sync_pending")
        current = read_bytes(path)
        if pending:
            if digest(json.dumps(pending["target"], ensure_ascii=False, indent=2).encode()) != pending["after_digest"]:
                raise ValueError("interrupted sync target was modified")
            if digest(current) not in (pending["before_digest"], pending["after_digest"]):
                raise ValueError("interrupted sync source differs; preserve both files and inspect conflict")
            if messages_digest(session.messages[:pending["count"]]) != pending["prefix_digest"]:
                raise ValueError("CLI history changed during interrupted sync")
            if digest(current) == pending["before_digest"]:
                current = atomic_json(path, pending["target"])
            update_index(desktop, json.loads(current))
            finish_sync(session, pending)
            return {"id": ident, "recovered": True}
        if digest(current) != origin.get("source_digest"):
            raise ValueError("desktop session changed since import/sync; no overwrite performed")
        members = portable_members(session.members)
        if count == len(session.messages) and messages_digest(members) == origin.get("members_digest", messages_digest([])):
            return {"id": ident, "appended": 0}
        source = json.loads(current)
        # Validate the whole history for duplicate IDs and unresolved calls, but append only new records.
        appended = desktop_messages(session.messages)[count:]
        target = {**source, "messages": [*source["messages"], *appended],
                  "updatedAt": int(time.time() * 1000), "archived": False, "lastInputTokens": 0}
        if members or "members" in source:
            target["members"] = members
        after_digest = digest(json.dumps(target, ensure_ascii=False, indent=2).encode())
        pending = {"before_digest": digest(current), "after_digest": after_digest, "target": target,
                   "count": len(session.messages),
                   "prefix_digest": messages_digest(session.messages), "members_digest": messages_digest(members)}
        origin["sync_pending"] = pending
        session.save()
        if read_bytes(path) != current:
            raise ValueError("desktop changed during sync; no overwrite performed")
        atomic_json(path, target)
        update_index(desktop, target)
        finish_sync(session, pending)
        return {"id": ident, "appended": len(appended)}


def finish_sync(session, pending):
    session.desktop_origin.update(source_digest=pending["after_digest"], synced_count=pending["count"],
                                  prefix_digest=pending["prefix_digest"], members_digest=pending.get("members_digest", messages_digest([])))
    session.desktop_origin.pop("sync_pending", None)
    session.save()
