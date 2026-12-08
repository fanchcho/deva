"""HTTP transport and common response validation for three model protocols."""
import json
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from .protocols import request_body, response_message


class Provider:
    def __init__(self, base_url, model, api_key="", timeout=120, headers=None,
                 adapter="openai", max_output=None):
        if urlsplit(base_url).scheme not in ("http", "https"):
            raise ValueError("base URL must use http or https")
        if adapter not in ("openai", "anthropic", "responses"):
            raise ValueError("unknown model adapter: " + adapter)
        self.adapter, self.max_output = adapter, max_output
        self.url = base_url.rstrip("/") + {"openai": "/chat/completions",
                                          "anthropic": "/v1/messages", "responses": "/responses"}[adapter]
        self.model, self.api_key, self.timeout = model, api_key, timeout
        self.headers = headers or {}

    def complete(self, messages, specs):
        body = request_body(self.adapter, self.model, messages, specs, self.max_output)
        headers = {**self.headers, "Content-Type": "application/json"}
        if self.adapter == "anthropic":
            headers.setdefault("anthropic-version", "2023-06-01")
            if self.api_key:
                headers["x-api-key"] = self.api_key
        elif self.api_key:
            headers["Authorization"] = "Bearer " + self.api_key
        request = Request(self.url, data=json.dumps(body).encode(), headers=headers)
        try:
            with urlopen(request, timeout=self.timeout) as response:
                payload = json.load(response)
        except HTTPError as exc:
            # Do not echo server bodies: gateways may include request credentials.
            raise RuntimeError(f"model endpoint returned HTTP {exc.code}") from None
        except (URLError, TimeoutError, OSError) as exc:
            raise RuntimeError(f"model connection failed ({type(exc).__name__})") from None
        except (ValueError, UnicodeError):
            raise RuntimeError("model endpoint returned invalid JSON") from None
        try:
            message = response_message(self.adapter, payload)
            if message.get("role") != "assistant":
                raise ValueError()
            calls = message.get("tool_calls") or []
            if not isinstance(calls, list):
                raise ValueError()
            ids = set()
            for call in calls:
                if (call["type"] != "function" or not isinstance(call["id"], str)
                        or not call["id"] or call["id"] in ids
                        or not isinstance(call["function"]["name"], str)
                        or not isinstance(call["function"]["arguments"], str)):
                    raise ValueError()
                ids.add(call["id"])
            if message.get("content") is not None and not isinstance(message["content"], str):
                raise ValueError()
            if not calls and not message.get("content"):
                raise RuntimeError("model returned an empty response")
            # Preserve reasoning/signature fields needed by compatible providers.
            return {k: v for k, v in message.items() if k in (
                "role", "content", "tool_calls", "reasoning_content", "refusal", "_native")}
        except (KeyError, IndexError, TypeError, AttributeError, ValueError):
            raise RuntimeError(f"invalid {self.adapter} response") from None
