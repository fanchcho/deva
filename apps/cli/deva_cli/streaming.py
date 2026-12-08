"""SSE framing and complete-response assembly; partial tool calls never execute."""
import json


def events(response):
    data, size = [], 0
    while True:
        raw = response.readline(1_048_577)
        if not raw:
            if data:
                raise RuntimeError("incomplete SSE event")
            return
        if len(raw) > 1_048_576:
            raise RuntimeError("SSE event exceeds size limit")
        line = raw.decode("utf-8").rstrip("\r\n")
        if not line:
            if data:
                yield "\n".join(data)
            data, size = [], 0
        elif line.startswith("data:"):
            value = line[5:].removeprefix(" ")
            size += len(raw)
            if size > 1_048_576:
                raise RuntimeError("SSE event exceeds size limit")
            data.append(value)


def receive_stream(adapter, response, emit):
    if adapter == "openai":
        return openai_stream(events(response), emit)
    if adapter == "anthropic":
        return anthropic_stream(events(response), emit)
    return responses_stream(events(response), emit)


def openai_stream(source, emit):
    message = {"role": "assistant", "content": ""}
    calls, reason = {}, None
    for data in source:
        if data == "[DONE]":
            break
        event = json.loads(data)
        if "error" in event:
            raise RuntimeError("model reported a stream error")
        choices = event.get("choices", [])
        if not choices:
            continue  # Usage-only chunk.
        choice = choices[0]
        if choice.get("index", 0) != 0 or reason is not None:
            raise ValueError("unexpected stream choice")
        delta = choice.get("delta", {})
        for key in ("content", "reasoning_content", "refusal"):
            text = delta.get(key)
            if text:
                message[key] = message.get(key, "") + text
                if key == "content":
                    emit(text)
        for fragment in delta.get("tool_calls", []):
            index = fragment["index"]
            call = calls.setdefault(index, {"id": "", "type": "function", "function": {"name": "", "arguments": ""}})
            for key in ("id", "type", "extra_content"):
                if fragment.get(key):
                    if key == "id" and call["id"] and call["id"] != fragment[key]:
                        raise ValueError("changing tool ID")
                    call[key] = fragment[key]
            for key in ("name", "arguments"):
                call["function"][key] += fragment.get("function", {}).get(key, "")
        reason = choice.get("finish_reason")
    if reason not in ("stop", "tool_calls"):
        raise RuntimeError("model stream incomplete: " + str(reason))
    if calls:
        message["tool_calls"] = [calls[i] for i in sorted(calls)]
    return {"choices": [{"message": message, "finish_reason": reason}]}


def anthropic_stream(source, emit):
    message, blocks, fragments, stopped = None, {}, {}, set()
    for data in source:
        event = json.loads(data)
        kind = event["type"]
        if kind == "error":
            raise RuntimeError("model reported a stream error")
        if kind == "ping":
            continue
        if kind == "message_start":
            if message is not None:
                raise ValueError("duplicate message start")
            message = event["message"]
            continue
        if message is None:
            raise ValueError("missing message start")
        if kind == "content_block_start":
            index = event["index"]
            if index in blocks:
                raise ValueError("duplicate content block")
            blocks[index] = event["content_block"]
            if blocks[index]["type"] == "text" and blocks[index].get("text"):
                emit(blocks[index]["text"])
        elif kind == "content_block_delta":
            index, delta = event["index"], event["delta"]
            if index in stopped:
                raise ValueError("delta after block stop")
            block = blocks[index]
            field = {"text_delta": "text", "thinking_delta": "thinking", "signature_delta": "signature"}.get(delta["type"])
            if field:
                block[field] = block.get(field, "") + delta[field]
                if field == "text":
                    emit(delta[field])
            elif delta["type"] == "input_json_delta":
                fragments[index] = fragments.get(index, "") + delta["partial_json"]
            else:
                raise ValueError("unsupported stream delta")
        elif kind == "content_block_stop":
            index = event["index"]
            if index not in blocks or index in stopped:
                raise ValueError("unexpected content stop")
            if index in fragments:
                blocks[index]["input"] = json.loads(fragments[index])
            stopped.add(index)
        elif kind == "message_delta":
            message.update(event["delta"])
        elif kind == "message_stop":
            if set(blocks) != stopped:
                raise RuntimeError("model stream incomplete: open content block")
            message["content"] = [blocks[i] for i in sorted(blocks)]
            return message
        else:
            raise ValueError("unsupported Anthropic stream event")
    raise RuntimeError("model stream incomplete: missing message_stop")


def responses_stream(source, emit):
    for data in source:
        event = json.loads(data)
        kind = event["type"]
        if kind in ("error", "response.failed", "response.incomplete"):
            raise RuntimeError("model stream incomplete or failed")
        if kind in ("response.output_text.delta", "response.refusal.delta"):
            emit(event["delta"])
        elif kind == "response.completed":
            # Completed response includes final function arguments, reasoning and signatures.
            return event["response"]
    raise RuntimeError("model stream incomplete: missing response.completed")
