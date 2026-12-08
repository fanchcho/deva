"""Real local MCP server used by optional integration tests."""
import asyncio
import os
from pathlib import Path
import sys

from mcp.server.fastmcp import FastMCP

server = FastMCP("CLI fixture", port=int(sys.argv[2]) if len(sys.argv) > 2 else 8000,
                 log_level="ERROR")


@server.tool()
def echo(text: str) -> dict[str, str | None]:
    return {"text": text, "cwd": str(Path.cwd()), "env": os.environ.get("DEVA_TEST_MCP")}


@server.tool()
def fail() -> str:
    raise ValueError("fixture failure")


@server.tool()
async def slow() -> str:
    await asyncio.sleep(5)
    return "late"


server.run(transport=sys.argv[1])
