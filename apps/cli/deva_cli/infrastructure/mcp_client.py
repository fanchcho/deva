"""Synchronous agent facade over an owned asynchronous MCP SDK lifecycle."""
import asyncio
from concurrent.futures import Future, TimeoutError as FutureTimeout
from contextlib import AsyncExitStack
import json
from importlib.metadata import version, PackageNotFoundError
from queue import Queue
import re
from threading import Thread


def configured_servers(desktop, persona):
    try:
        configs = desktop.read("mcp.json")["mcpServers"]
    except FileNotFoundError:
        return []
    section = desktop.read("config.json").get("mcp", {})
    result = []
    for ident, config in configs.items():
        if section.get("enabled", {}).get(ident) is not True:
            continue
        roles = section.get("roles", {}).get(ident)
        if isinstance(roles, list) and (not persona or persona["id"] not in roles):
            continue
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", ident):
            raise ValueError("invalid MCP server ID")
        config = dict(config)
        for field in ("env", "headers"):
            values = {}
            for key, value in config.get(field, {}).items():
                if isinstance(value, dict) and isinstance(value.get("secretRef"), str):
                    value = desktop.credentials.get(f"mcp:{ident}:{value['secretRef']}")
                    if not value:
                        raise ValueError(f"MCP {ident} credential unavailable for {field}.{key}")
                if not isinstance(value, str):
                    raise ValueError(f"MCP {ident} invalid {field} value")
                values[key] = value
            if field in config:
                config[field] = values
        if config.get("transport") not in ("stdio", "http", "sse"):
            raise ValueError(f"MCP {ident} has unsupported transport")
        result.append({**config, "id": ident})
    return result


def qualified_name(server, tool, used):
    def clean(value):
        # JavaScript replaces UTF-16 code units, including both halves of an astral character.
        encoded = value.encode("utf-16-le", errors="surrogatepass")
        units = "".join(chr(int.from_bytes(encoded[i:i+2], "little")) for i in range(0, len(encoded), 2))
        return re.sub(r"[^A-Za-z0-9_-]", "_", units) or "_"
    base = clean(server) + "__" + clean(tool)
    if len(base) > 64:
        number = 0
        for char in base:
            number = (number * 31 + ord(char)) & 0xffffffff
        digits = "0123456789abcdefghijklmnopqrstuvwxyz"
        hashed = ""
        while number:
            hashed = digits[number % 36] + hashed
            number //= 36
        base = base[:59] + "_" + (hashed or "0")[:4].rjust(4, "0")
    name, index = base, 2
    while name in used:
        suffix = "_" + str(index)
        name = base[:64-len(suffix)] + suffix
        index += 1
    used.add(name)
    return name


class McpClient:
    def __init__(self, configs, workspace, approve, reserved=(), timeout=30):
        self.configs, self.workspace, self.approve = configs, workspace, approve
        self.timeout, self.reserved = timeout, set(reserved)
        self.specs, self.routes = [], {}
        self.queue, self.ready = Queue(), Future()
        self.thread = None
        self.closed = False
        self.failure = None

    def start(self):
        if not self.configs:
            return self
        try:
            installed = version("mcp")
        except PackageNotFoundError:
            raise RuntimeError("MCP requires optional dependency: pip install './apps/cli[mcp]'") from None
        if installed != "1.26.0":
            raise RuntimeError("MCP requires mcp==1.26.0; install './apps/cli[mcp]' in an isolated environment")
        self.thread = Thread(target=self.worker, name="deva-mcp", daemon=True)
        self.thread.start()
        try:
            self.ready.result(timeout=self.timeout * len(self.configs) + 5)
        except BaseException:
            self.close()
            raise
        return self

    def worker(self):
        try:
            asyncio.run(self.run())
        except BaseException as exc:
            error = RuntimeError(f"MCP connection failed ({type(exc).__name__}); check server configuration")
            self.failure = error
            if not self.ready.done():
                self.ready.set_exception(error)
            while not self.queue.empty():
                item = self.queue.get_nowait()
                if item is not None and not item[2].done():
                    item[2].set_exception(error)

    async def run(self):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client
        from mcp.client.sse import sse_client
        from mcp.client.streamable_http import streamable_http_client
        from httpx import AsyncClient, Timeout
        from datetime import timedelta
        async with AsyncExitStack() as stack:
            used = set(self.reserved)
            for config in self.configs:
                async with asyncio.timeout(self.timeout):
                    transport = config["transport"]
                    if transport == "stdio":
                        context = stdio_client(StdioServerParameters(command=config["command"],
                            args=config.get("args", []), env=config.get("env"), cwd=str(self.workspace)))
                    elif transport == "sse":
                        context = sse_client(config["url"], headers=config.get("headers"), timeout=self.timeout)
                    else:
                        http = await stack.enter_async_context(AsyncClient(
                            headers=config.get("headers"), timeout=Timeout(self.timeout, read=300)))
                        context = streamable_http_client(config["url"], http_client=http)
                    streams = await stack.enter_async_context(context)
                    session = await stack.enter_async_context(ClientSession(streams[0], streams[1],
                                                              read_timeout_seconds=timedelta(seconds=self.timeout)))
                    await session.initialize()
                    cursor, seen = None, set()
                    while True:
                        page = await session.list_tools(cursor=cursor)
                        for tool in page.tools:
                            name = qualified_name(config["id"], tool.name, used)
                            self.routes[name] = (session, tool.name)
                            self.specs.append({"type": "function", "function": {"name": name,
                                "description": tool.description or "", "parameters": tool.inputSchema}})
                        cursor = page.nextCursor
                        if not cursor:
                            break
                        if cursor in seen:
                            raise ValueError("repeated MCP tools cursor")
                        seen.add(cursor)
            self.ready.set_result(True)
            while True:
                item = await asyncio.to_thread(self.queue.get)
                if item is None:
                    break
                name, args, future = item
                try:
                    session, remote = self.routes[name]
                    response = await asyncio.wait_for(session.call_tool(remote, args), self.timeout)
                    payload = response.model_dump(mode="json", exclude_none=True)
                    # Text/structured output is usable now; images are retained as explicit metadata only.
                    for block in payload.get("content", []):
                        if block.get("type") in ("image", "audio"):
                            block.pop("data", None)
                            block["unsupportedByCli"] = True
                        resource = block.get("resource", {})
                        if "blob" in resource:
                            resource.pop("blob")
                            resource["unsupportedByCli"] = True
                    future.set_result(json.dumps(payload, ensure_ascii=False))
                except TimeoutError:
                    future.set_exception(RuntimeError("MCP call timed out; execution outcome may be unknown"))
                except Exception as exc:
                    future.set_exception(RuntimeError(f"MCP tool failed ({type(exc).__name__})"))

    def call(self, name, arguments, approve=None):
        if self.closed or name not in self.routes:
            raise ValueError("MCP tool unavailable")
        if self.failure:
            raise self.failure
        args = json.loads(arguments)
        if not isinstance(args, dict):
            raise ValueError("MCP arguments must be an object")
        from jsonschema import validate, ValidationError, SchemaError
        spec = next(s for s in self.specs if s["function"]["name"] == name)
        try:
            validate(args, spec["function"]["parameters"])
        except (ValidationError, SchemaError):
            raise ValueError("MCP arguments or tool schema invalid") from None
        if not (approve or self.approve)(name, args):
            return "Denied by user; MCP tool not called."
        future = Future()
        self.queue.put((name, args, future))
        try:
            value = future.result(timeout=self.timeout + 5)
            return value[:24000] + ("\n[output truncated]" if len(value) > 24000 else "")
        except FutureTimeout:
            self.close()
            raise RuntimeError("MCP call timed out; execution outcome may be unknown") from None

    def close(self):
        if self.closed:
            return
        self.closed = True
        if self.thread:
            self.queue.put(None)
            self.thread.join(timeout=self.timeout + 5)
