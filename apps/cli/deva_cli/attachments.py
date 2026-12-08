"""Workspace attachments and desktop media references in a common content-block format."""
import base64
import hashlib
import re

IMAGE_LIMIT = 5 * 1024 * 1024
PDF_LIMIT = 20 * 1024 * 1024
TEXT_LIMIT = 512 * 1024


def media_type(raw):
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if raw.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if raw.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if raw.startswith(b"RIFF") and raw[8:12] == b"WEBP":
        return "image/webp"
    if raw.startswith(b"%PDF-"):
        return "application/pdf"
    return None


def binary_part(part, desktop=None):
    data = part.get("data")
    blob = part.get("blob")
    if blob is not None:
        if not desktop or not isinstance(blob, str) or not re.fullmatch(r"[0-9a-f]{64}", blob):
            raise ValueError("invalid desktop media reference")
        path = desktop.home / "data/media" / blob
        if not path.resolve().is_relative_to(desktop.home):
            raise ValueError("desktop media path escapes DEVA_HOME")
        with path.open("rb") as handle:
            raw = handle.read(PDF_LIMIT + 1)
        if len(raw) > PDF_LIMIT:
            raise ValueError("desktop media exceeds attachment limit")
        data = base64.b64encode(raw).decode()
        # Desktop keys hash the base64 string, not raw bytes (media-store.ts).
        if hashlib.sha256(data.encode()).hexdigest() != blob:
            raise ValueError("desktop media blob is corrupt")
    if not isinstance(data, str) or len(data) > (PDF_LIMIT + 2) // 3 * 4:
        raise ValueError("invalid or oversized attachment data")
    raw = base64.b64decode(data, validate=True)
    mime = media_type(raw)
    expected = "document" if mime == "application/pdf" else "image"
    if not mime or part.get("mediaType") != mime or part.get("type") != expected:
        raise ValueError("attachment content does not match media type")
    if len(raw) > (PDF_LIMIT if expected == "document" else IMAGE_LIMIT):
        raise ValueError("attachment exceeds type size limit")
    return {"type": expected, "mediaType": mime, "data": data,
            **({"name": part["name"]} if isinstance(part.get("name"), str) else {})}


def attach_prompt(workspace, prompt, paths):
    if not paths:
        return prompt
    parts = [{"type": "text", "text": prompt or "请理解并处理上述附件。"}]
    for value in paths:
        path = (workspace / value).resolve(strict=True)
        if not path.is_relative_to(workspace):
            raise ValueError("attachment is outside workspace")
        if path.is_dir():
            parts.append({"type": "text", "text": "[附件文件夹] " + str(path)})
            continue
        if not path.is_file():
            raise ValueError("attachment must be a regular file")
        with path.open("rb") as handle:
            raw = handle.read(PDF_LIMIT + 1)
        mime = media_type(raw)
        if mime:
            parts.append(binary_part({"type": "document" if mime == "application/pdf" else "image",
                                      "mediaType": mime, "data": base64.b64encode(raw).decode(), "name": path.name}))
        elif len(raw) <= TEXT_LIMIT and b"\0" not in raw:
            try:
                text = raw.decode("utf-8-sig")
            except UnicodeError:
                text = None
            parts.append({"type": "text", "text": "[附件文件] " + str(path) + "\n" + text
                          if text is not None else "[附件文件路径] " + str(path)})
        else:
            parts.append({"type": "text", "text": "[附件文件路径] " + str(path)})
    return parts


def wire_content(adapter, content):
    if isinstance(content, str) or content is None:
        return content
    result = []
    for part in content:
        if part["type"] == "text":
            result.append({"type": "input_text" if adapter == "responses" else "text", "text": part["text"]})
            continue
        part = binary_part(part)
        mime, data = part["mediaType"], part["data"]
        if adapter == "anthropic":
            result.append({"type": part["type"], "source": {"type": "base64", "media_type": mime, "data": data}})
        elif adapter == "responses":
            if part["type"] == "image":
                result.append({"type": "input_image", "image_url": f"data:{mime};base64,{data}"})
            else:
                result.append({"type": "input_file", "filename": part.get("name", "document.pdf"),
                               "file_data": f"data:{mime};base64,{data}"})
        elif part["type"] == "image":
            result.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{data}"}})
        else:
            raise ValueError("PDF input requires Anthropic or Responses; Chat Completions cannot read this attachment")
    return result
