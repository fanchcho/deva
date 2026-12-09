"""Refresh desktop-selected settings at turn boundaries, then share completed history."""
import os

from deva_cli.infrastructure.desktop.desktop_exchange import exchange_session
from deva_cli.infrastructure.mcp_client import McpClient, configured_servers
from deva_cli.infrastructure.desktop.personas import bind_persona, selected_desktop_model
from deva_cli.infrastructure.models.provider import Provider


def refresh_runtime(args, desktop, session, provider, tools):
    # A failed/limited parent turn can leave children to finish. Collect before
    # sharing histories or replacing transports that those children still use.
    if tools.subagents:
        tools.subagents.deliver(wait=True)
    if not desktop:
        return
    if getattr(desktop, "live", False):
        exchange_session(desktop, session)
    persona = bind_persona(session, desktop, args.persona)
    tools.extensions.persona = persona
    selected = selected_desktop_model(desktop, args.desktop_model, session) if not args.model else {}
    adapter = args.adapter or selected.get("adapter") or "openai"
    key = os.environ.get("ANTHROPIC_API_KEY" if adapter == "anthropic" else "OPENAI_API_KEY", "")
    if selected and not key:
        key = desktop.credentials.get(selected["provider_id"]) or ""
    url = args.base_url or selected.get("base_url") or (
        "https://api.anthropic.com" if adapter == "anthropic" else "https://api.openai.com/v1")
    fresh = Provider(url, args.model or selected["model"], key, args.timeout,
                     selected.get("headers"), adapter, args.max_output or selected.get("max_output"))
    fresh.stream_output, fresh.context_budget = args.stream, args.context_budget or selected.get("context_window")
    provider.__dict__.update(fresh.__dict__)
    if args.mcp:
        configs = configured_servers(desktop, persona)
        if not tools.mcp or tools.mcp.configs != configs:
            if tools.mcp:
                tools.mcp.close()
            tools.mcp = None
            tools.mcp = McpClient(configs, session.workspace, tools.approve,
                                 reserved=[s["function"]["name"] for s in tools.specs()]).start()


def share_turn(desktop, session):
    if desktop and getattr(desktop, "live", False):
        exchange_session(desktop, session)
