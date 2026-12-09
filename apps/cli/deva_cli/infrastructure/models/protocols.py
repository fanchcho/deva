"""Wire formats for the desktop's three provider adapters."""
import json
from deva_cli.core.attachments import wire_content


def tool_call(ident, name, arguments):
    return {"id": ident, "type": "function", "function": {"name": name, "arguments": arguments}}


def request_body(adapter, model, messages, specs, max_output):
    system = "\n".join(m["content"] for m in messages if m["role"] == "system")
    history = [m for m in messages if m["role"] != "system"]
    if adapter == "openai":
        body = {"model": model, "messages": [
            {k: wire_content(adapter, v) if k == "content" else v
             for k, v in m.items() if k != "_native"} for m in messages],
            "tools": specs, "stream": False}
        if max_output:
            body["max_completion_tokens"] = max_output
        return body
    if adapter == "anthropic":
        return {"model": model, "system": system, "messages": anthropic_messages(history),
                "max_tokens": max_output or 8192, "stream": False,
                "tools": [{"name": t["function"]["name"], "description": t["function"]["description"],
                           "input_schema": t["function"]["parameters"]} for t in specs]}
    body = {"model": model, "instructions": system, "input": responses_input(history),
            "tools": [{"type": "function", **t["function"]} for t in specs],
            "store": False, "stream": False, "include": ["reasoning.encrypted_content"]}
    if max_output:
        body["max_output_tokens"] = max_output
    return body


def anthropic_messages(history):
    result = []
    for message in history:
        role = message["role"]
        native = message.get("_native", {})
        if native.get("adapter") == "anthropic":
            blocks = native["content"]
        elif role == "tool":
            role = "user"
            blocks = [{"type": "tool_result", "tool_use_id": message["tool_call_id"],
                       "content": message["content"]}]
        else:
            content = message.get("content")
            blocks = (wire_content("anthropic", content) if isinstance(content, list)
                      else ([{"type": "text", "text": content}] if content else []))
            for call in message.get("tool_calls") or []:
                blocks.append({"type": "tool_use", "id": call["id"], "name": call["function"]["name"],
                               "input": json.loads(call["function"]["arguments"])})
        if result and result[-1]["role"] == role:
            result[-1]["content"].extend(blocks)
        else:
            result.append({"role": role, "content": list(blocks)})
    return result


def responses_input(history):
    result = []
    for message in history:
        native = message.get("_native", {})
        if native.get("adapter") == "responses":
            result.extend(native["output"])
        elif message["role"] == "tool":
            result.append({"type": "function_call_output", "call_id": message["tool_call_id"],
                           "output": message["content"]})
        else:
            if message.get("content"):
                result.append({"role": message["role"], "content": wire_content("responses", message["content"])})
            for call in message.get("tool_calls") or []:
                result.append({"type": "function_call", "call_id": call["id"],
                               "name": call["function"]["name"], "arguments": call["function"]["arguments"]})
    return result


def response_message(adapter, payload):
    if adapter == "openai":
        choice = payload["choices"][0]
        if choice.get("finish_reason") in ("length", "content_filter"):
            raise RuntimeError("model response incomplete: " + choice["finish_reason"])
        return choice["message"]
    texts, calls = [], []
    if adapter == "anthropic":
        if payload.get("type") != "message" or payload.get("role") != "assistant":
            raise ValueError("invalid Anthropic message")
        if payload.get("stop_reason") not in ("end_turn", "tool_use", "stop_sequence"):
            raise RuntimeError("model response incomplete: " + str(payload.get("stop_reason")))
        blocks = payload["content"]
        for block in blocks:
            kind = block["type"]
            if kind == "text":
                texts.append(block["text"])
            elif kind == "tool_use":
                if not isinstance(block["input"], dict):
                    raise ValueError("invalid tool input")
                calls.append(tool_call(block["id"], block["name"], json.dumps(block["input"])))
            elif kind not in ("thinking", "redacted_thinking"):
                raise ValueError("unsupported Anthropic content")
        native = {"adapter": adapter, "content": blocks}
    else:
        if payload.get("status") != "completed":
            raise RuntimeError("model response incomplete: " + str(payload.get("status")))
        for item in payload["output"]:
            kind = item["type"]
            if kind == "function_call":
                if item.get("status", "completed") != "completed":
                    raise ValueError("incomplete function call")
                calls.append(tool_call(item["call_id"], item["name"], item["arguments"]))
            elif kind == "message":
                if item["role"] != "assistant":
                    raise ValueError("invalid output role")
                for block in item["content"]:
                    if block["type"] == "output_text":
                        texts.append(block["text"])
                    elif block["type"] == "refusal":
                        texts.append(block["refusal"])
                    else:
                        raise ValueError("unsupported response content")
            elif kind != "reasoning":
                raise ValueError("unsupported response item")
        native = {"adapter": adapter, "output": payload["output"]}
    return {"role": "assistant", "content": "\n".join(texts) or None,
            "tool_calls": calls, "_native": native}
