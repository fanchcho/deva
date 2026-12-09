"""Desktop-format memory mutations for explicitly offline desktop data."""
import hashlib
import json
import re
import secrets
import sys
import time

from deva_cli.infrastructure.persistence.storage import atomic_json, file_lock, read_bytes
from deva_cli.infrastructure.persistence.data_lock import data_home_lock

TYPES = {"user": "用户", "feedback": "做事方式", "project": "进展", "reference": "资料"}


def units(text):
    return len(text.encode("utf-16-le")) // 2


def line_size(entry):
    return units(f'- [{entry["id"]}] {TYPES[entry["type"]]} · {entry["title"]}')


def location(extensions, args):
    ident = args.get("id")
    if ident and not re.fullmatch(r"[mrp]_[a-zA-Z0-9_-]+", ident):
        raise ValueError("invalid memory ID")
    inferred = {"m": "global", "r": "role", "p": "project"}.get(ident[0]) if ident else None
    scope = args.get("scope") or inferred or "global"
    if inferred and scope != inferred:
        raise ValueError("memory scope conflicts with ID")
    metadata = {"version": 2}
    if scope == "global":
        relative, prefix = "memory.json", "m_"
    elif scope == "role" and extensions.persona:
        persona_id = extensions.persona["id"]
        relative, prefix = f"personas/memory/{persona_id}.json", "r_"
        metadata["personaId"] = persona_id
    elif scope == "project":
        root = str(extensions.workspace.resolve())
        normalized = root.rstrip("/\\")
        if sys.platform in ("win32", "darwin"):
            normalized = normalized.lower()
        key = hashlib.sha1(normalized.encode()).hexdigest()[:24]
        relative, prefix = f"projects/{key}/memory.json", "p_"
        metadata["root"] = root
    else:
        raise ValueError("memory scope is unavailable")
    path = (extensions.desktop.home / relative).resolve()
    if not path.is_relative_to(extensions.desktop.home):
        raise ValueError("memory path escapes DEVA_HOME")
    return path, prefix, metadata, (60, 3000) if scope == "project" else (100, 4000)


def mutate_memory(extensions, args, delete=False):
    if getattr(extensions.desktop, "live", False):
        if not extensions.allow_memory_write:
            raise ValueError("memory writes are not enabled")
        _, prefix, metadata, _ = location(extensions, args)
        scope = {"kind": {"m_": "global", "r_": "role", "p_": "project"}[prefix]}
        scope.update({k: metadata[k] for k in ("root", "personaId") if k in metadata})
        return extensions.desktop.call("memory", scope=scope, id=args.get("id"), delete=delete,
                                       value={k: v for k, v in args.items() if k in ("title", "body", "type")})
    with data_home_lock(extensions.desktop.home):
        return mutate_locked_memory(extensions, args, delete)


def mutate_locked_memory(extensions, args, delete=False):
    if not extensions.allow_memory_write:
        raise ValueError("memory writes require --desktop-write-offline; close desktop writers first")
    path, prefix, metadata, limits = location(extensions, args)
    with file_lock(path):
        before = read_bytes(path)
        data = json.loads(before) if before is not None else {**metadata, "entries": []}
        entries = data.get("entries")
        if not isinstance(entries, list) or any(not isinstance(e, dict) or
                not all(k in e for k in ("id", "title", "type", "body")) or e["type"] not in TYPES for e in entries):
            raise ValueError("invalid or legacy memory file; no changes made")
        hit = next((e for e in entries if e["id"] == args.get("id")), None)
        if delete:
            if hit is None:
                return {"ok": True, "deleted": False}
            entries.remove(hit)
            result = {"ok": True, "deleted": True, "id": hit["id"]}
        else:
            if args.get("id") and hit is None:
                raise ValueError("memory ID not found in this scope")
            result = update_entry(entries, hit, args, prefix, limits)
        if read_bytes(path) != before:
            raise RuntimeError("memory changed during update; retry after stopping other writers")
        atomic_json(path, {**data, **metadata, "entries": entries})
        return result


def update_entry(entries, hit, args, prefix, limits):
    kind = args.get("type", (hit or {}).get("type"))
    title = re.sub(r"\s+", " ", args.get("title", (hit or {}).get("title", ""))).strip()
    body = args.get("body", (hit or {}).get("body", "")).replace("\r\n", "\n").replace("\r", "\n")
    body = re.sub(r"\n{3,}", "\n\n", re.sub(r"[ \t]+\n", "\n", body)).strip()
    if kind not in TYPES or not title or units(title) > 60 or units(body) > 1500:
        raise ValueError("valid type, nonempty title <=60 and body <=1500 UTF-16 units required")
    twin = next((e for e in entries if e is not hit and e["title"].lower() == title.lower()), None)
    if twin:
        if hit is None and twin["type"] == kind and twin["body"] == body:
            return {"ok": True, "entry": twin, "created": False}
        raise ValueError("duplicate title; update memory " + twin["id"])
    now = int(time.time() * 1000)
    ident = prefix + secrets.token_hex(4)
    while any(e["id"] == ident for e in entries):
        ident = prefix + secrets.token_hex(4)
    entry = {**(hit or {"id": ident, "createdAt": now}), "type": kind, "title": title, "body": body, "updatedAt": now}
    growth = line_size(entry) - (line_size(hit) if hit else 0)
    if hit is None and len(entries) >= limits[0]:
        raise ValueError("memory entry limit reached; merge or delete existing entries")
    if sum(line_size(e) for e in entries) + growth > limits[1] and growth > 0:
        raise ValueError("memory index budget reached; shorten or merge entries")
    if hit is None:
        entries.append(entry)
    else:
        hit.update(entry)
    return {"ok": True, "entry": entry, "created": hit is None}
