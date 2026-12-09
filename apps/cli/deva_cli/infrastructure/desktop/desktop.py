"""Read desktop configuration and import supported model context without changing it."""
import json
from pathlib import Path
import re
from copy import deepcopy

RESERVED = {"authorization", "x-api-key", "content-type", "content-length",
            "host", "connection", "transfer-encoding"}


def headers(raw):
    result = {}
    for key, value in (raw.items() if isinstance(raw, dict) else []):
        if not isinstance(value, str):
            continue
        key, value = key.strip().lower(), value.strip()
        if (not key or not value or key in RESERVED
                or not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", key)
                or not re.fullmatch(r"[\t\x20-\x7e]*", value)):
            continue
        if key not in result and len(result) == 32:
            break
        result[key] = value
    return result


class Desktop:
    def __init__(self, home):
        self.home = Path(home).resolve(strict=True)
        from deva_cli.infrastructure.desktop.credentials import Credentials
        self.credentials = Credentials(self)

    def read(self, relative):
        path = (self.home / relative).resolve(strict=True)
        if not path.is_relative_to(self.home):
            raise ValueError("desktop data path escapes DEVA_HOME")
        return json.loads(path.read_text(encoding="utf-8"))

    def model(self, ref=None):
        models = self.read("config.json").get("models", {})
        reference = ref or models.get("activeModelId", "")
        pid, separator, mid = reference.partition(":")
        if not separator:
            raise ValueError("desktop has no valid default model reference")
        pid, mid = pid.strip(), mid.strip()
        for provider in models.get("providers", []):
            if provider.get("id") != pid:
                continue
            if not any(m.get("id") == mid for m in provider.get("models", [])):
                break
            adapter = provider.get("adapter", "anthropic")
            if adapter not in ("openai", "anthropic", "responses"):
                raise ValueError(f"desktop adapter {adapter!r} is not yet supported by Python CLI")
            definition = next(m for m in provider["models"] if m.get("id") == mid)
            maximum = definition.get("maxOutput")
            if not isinstance(maximum, int) or isinstance(maximum, bool) or not 256 <= maximum <= 2_000_000:
                maximum = None
            window = definition.get("contextWindow")
            if type(window) is not int or not 1000 <= window <= 20_000_000:
                window = None
            return {"context_window": window, "model": mid, "base_url": provider["apiHost"], "provider_id": pid,
                    "adapter": adapter, "max_output": maximum, "headers": headers(provider.get("headers"))}
        raise ValueError("desktop model reference not found: " + reference)

    def chat(self, ident):
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,120}", ident):
            raise ValueError("invalid desktop session ID")
        data = self.read(Path("data/chats") / (ident + ".json"))
        if data.get("id") != ident or not isinstance(data.get("messages"), list):
            raise ValueError("invalid desktop session")
        return data

    def snapshot(self, ident):
        from deva_cli.infrastructure.desktop.desktop_sync import digest
        data = self.chat(ident)
        raw = (self.home / "data/chats" / (ident + ".json")).read_bytes()
        if json.loads(raw) != data:
            raise ValueError("desktop session changed during import; retry")
        return data, digest(raw)

    def sessions(self):
        directory = (self.home / "data/chats").resolve()
        if not directory.is_relative_to(self.home):
            raise ValueError("desktop chat directory escapes DEVA_HOME")
        for path in sorted(directory.glob("*.json")):
            if path.name == "_index.json":
                continue
            data = self.chat(path.stem)
            yield {key: data.get(key) for key in ("id", "title", "focusRoot", "model", "updatedAt")}


def active_messages(messages):
    """Match desktop model-view.ts, including compaction within a turn."""
    def summary(message):
        return (message["role"] == "user" and isinstance(message["content"], str)
                and message["content"].startswith("⟦deva:compaction⟧"))

    def genuine(message):
        content = message["content"]
        return message["role"] == "user" and (
            not content.startswith(("⟦deva:compaction⟧", "⟦deva:auto⟧")) if isinstance(content, str)
            else not any(part["type"] == "tool_result" for part in content))

    for index in range(len(messages) - 1, -1, -1):
        if not summary(messages[index]):
            continue
        tail = messages[index:]
        if index + 1 < len(messages) and not genuine(messages[index + 1]):
            for previous in reversed(messages[:index]):
                if genuine(previous):
                    return [previous, *tail]
        return tail
    return messages


def convert_messages(messages, desktop=None):
    """Convert text/tool history. Reject unsupported blocks rather than omit them."""
    result = []
    for message in active_messages(messages):
        role, content = message["role"], message["content"]
        if role not in ("assistant", "user"):
            raise ValueError("unsupported desktop message role: " + role)
        if isinstance(content, str):
            result.append(restore_native(message, {"role": role, "content": content}))
            continue
        texts, calls, outputs, media = [], [], [], []
        for part in content:
            kind = part["type"]
            if kind == "text":
                texts.append(part["text"])
            elif kind in ("image", "document") and role == "user" and desktop:
                from deva_cli.core.attachments import binary_part
                media.append(binary_part(part, desktop))
            elif kind == "tool_use" and role == "assistant":
                call = {"type": "function", "id": part["id"], "function": {
                    "name": part["name"], "arguments": json.dumps(part["input"], ensure_ascii=False)}}
                if part.get("signature"):
                    call["extra_content"] = {"google": {"thought_signature": part["signature"]}}
                calls.append(call)
            elif kind == "tool_result" and role == "user" and not part.get("images"):
                outputs.append({"role": "tool", "tool_call_id": part["toolUseId"], "content": part["content"]})
            else:
                raise ValueError(f"desktop content {kind!r} is not yet supported; source was not modified")
        result.extend(outputs)
        if texts or calls or media:
            content = "\n".join(texts) or None
            if media:
                content = ([{"type": "text", "text": content}] if content else []) + media
            converted = {"role": role, "content": content}
            if calls:
                converted["tool_calls"] = calls
            result.append(restore_native(message, converted))
    return result


def restore_native(source, converted):
    state = source.get("cliState")
    if (converted["role"] == "assistant" and isinstance(state, dict)
            and state.get("content") == source["content"]):
        for key in ("_native", "reasoning_content"):
            if key in state:
                converted[key] = deepcopy(state[key])
    return converted


def import_chat(desktop, ident, session, member=False):
    from deva_cli.infrastructure.desktop.desktop_sync import messages_digest
    data, revision = desktop.snapshot(ident)
    if data.get("focusRoot") and Path(data["focusRoot"]).resolve() != session.workspace:
        raise ValueError("desktop session workspace differs; pass its focusRoot as --workspace")
    if data.get("parentId") and not member:
        raise ValueError("import the parent conversation to continue a desktop member")
    session.members = deepcopy(data.get("members", []))
    if data.get("personaId"):
        from deva_cli.infrastructure.desktop.personas import bind_persona
        bind_persona(session, desktop, data["personaId"])
    # Desktop saves the active model prefix in messages even when older display history is split.
    session.messages = convert_messages(data["messages"], desktop)
    session.desktop_origin = {"home": str(desktop.home), "id": ident, "model": data.get("model"),
                              "source_digest": revision}
    if getattr(desktop, "live", False):
        session.desktop_origin["transport"] = "live"
    session.desktop_origin.update(synced_count=len(session.messages), prefix_digest=messages_digest(session.messages),
                                  members_digest=messages_digest(data.get("members", [])))
    session.repair_pending()
    return data.get("model")
