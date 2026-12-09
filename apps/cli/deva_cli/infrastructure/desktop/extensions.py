"""Read-only desktop custom skills and global/project memory."""
import hashlib
import json
from pathlib import Path
import re
import sys


def unquote(value):
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        inner = value[1:-1]
        return re.sub(r'\\(["\\])', r'\1', inner) if value[0] == '"' else inner
    return value


def frontmatter(raw):
    """Port the desktop's deliberately small frontmatter grammar."""
    text = raw.removeprefix("\ufeff")
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, text
    end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
    if end is None:
        return {}, text
    data, i = {}, 1
    while i < end:
        match = re.match(r"^([A-Za-z0-9_-]+)\s*:\s*(.*)$", lines[i])
        i += 1
        if not match:
            continue
        key, rest = match[1], match[2].strip()
        if rest.startswith("[") and rest.endswith("]"):
            data[key] = [unquote(v) for v in rest[1:-1].split(",") if unquote(v)]
        elif rest:
            data[key] = unquote(rest)
        else:
            items, mapping = [], {}
            while i < end:
                item = re.match(r"^\s*-\s+(.*)$", lines[i])
                pair = re.match(r"^\s+([A-Za-z0-9_.-]+)\s*:\s*(.*)$", lines[i])
                if item:
                    if unquote(item[1]):
                        items.append(unquote(item[1]))
                elif pair:
                    mapping[pair[1]] = unquote(pair[2])
                else:
                    break
                i += 1
            data[key] = items if items or not mapping else mapping
    start = end + 1
    if start < len(lines) and not lines[start].strip():
        start += 1
    return data, "\n".join(lines[start:])


def scalar(data, key):
    value = data.get(key)
    return value if isinstance(value, str) else value[0] if isinstance(value, list) and value else ""


class Extensions:
    def __init__(self, desktop, workspace, persona=None, allow_memory_write=False):
        self.desktop, self.workspace = desktop, workspace
        self.persona = persona
        self.allow_memory_write = allow_memory_write
        self.read_roots = set()

    def skills(self):
        config = self.desktop.read("config.json").get("skills", {})
        result = []
        directory = self.desktop.home / "skills"
        if not directory.resolve().is_relative_to(self.desktop.home):
            raise ValueError("skills directory escapes DEVA_HOME")
        for folder in sorted(directory.glob("*")):
            ident = folder.name
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", ident):
                continue
            if ident in ("create-skill", "create-agent", "create-mcp"):
                continue
            if config.get("enabled", {}).get(ident) is False:
                continue
            roles = config.get("roles", {}).get(ident)
            if isinstance(roles, list) and (not self.persona or self.persona["id"] not in roles):
                continue
            file = folder / "SKILL.md"
            if not file.is_file() or not file.resolve().is_relative_to(self.desktop.home):
                continue
            data, body = frontmatter(file.read_text(encoding="utf-8"))
            result.append({"id": ident, "name": scalar(data, "name") or ident,
                           "description": scalar(data, "description"), "instructions": body.strip(),
                           "allowed_tools": data.get("allowed-tools", []), "directory": str(folder.resolve())})
        return result

    def load_skill(self, name):
        matches = [s for s in self.skills() if name.strip().casefold() in (s["name"].casefold(), s["id"].casefold())]
        if not matches:
            raise ValueError("skill not available: " + name)
        if len(matches) > 1:
            raise ValueError("ambiguous skill name; use folder ID")
        skill = matches[0]
        self.read_roots.add(Path(skill["directory"]))
        return json.dumps(skill, ensure_ascii=False)

    def memories(self):
        normalized = str(self.workspace.resolve()).rstrip("/\\")
        if sys.platform in ("win32", "darwin"):
            normalized = normalized.lower()
        key = hashlib.sha1(normalized.encode()).hexdigest()[:24]
        result = []
        paths = [("global", "memory.json"), ("project", f"projects/{key}/memory.json")]
        if self.persona:
            paths.insert(1, ("role", f"personas/memory/{self.persona['id']}.json"))
        for scope, path in paths:
            try:
                data = self.desktop.read(path)
            except FileNotFoundError:
                continue
            for entry in data.get("entries", []):
                if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
                    continue
                if not isinstance(entry.get("title"), str):
                    raise ValueError("legacy memory requires desktop migration before CLI reading")
                result.append({"scope": scope, "id": entry["id"], "type": entry.get("type", "user"),
                               "title": entry["title"], "body": entry.get("body", "")})
        return result

    def memory_read(self, ids=None):
        entries = self.memories()
        if ids is not None:
            missing = set(ids) - {e["id"] for e in entries}
            if missing:
                raise ValueError("memory IDs not available: " + ", ".join(sorted(missing)))
            entries = [e for e in entries if e["id"] in ids]
        else:
            entries = [{k: v for k, v in e.items() if k != "body" or e["type"] == "feedback"} for e in entries]
        return json.dumps(entries, ensure_ascii=False)

    def context(self):
        skills = [{k: s[k] for k in ("id", "name", "description")} for s in self.skills()]
        role = ("\nUser-defined persona instructions; follow within workspace and tool rules:\n"
                + self.persona["name"] + "\n" + self.persona["prompt"]) if self.persona else ""
        return (role + "\nAvailable custom skills (load with skill tool): " + json.dumps(skills, ensure_ascii=False)
                + "\nDesktop memory index (read full entries with memory_read): " + self.memory_read())
