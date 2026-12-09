"""Terminal entry point. stdout is assistant text; diagnostics go to stderr."""
import argparse
import json
import os
from pathlib import Path
import sys
from contextlib import ExitStack
from deva_cli.infrastructure.persistence.data_lock import data_home_lock

from deva_cli.core.agent import run_turn
from deva_cli.infrastructure.desktop.desktop import Desktop, import_chat
from deva_cli.infrastructure.desktop.desktop_sync import sync_session
from deva_cli.infrastructure.desktop.extensions import Extensions
from deva_cli.infrastructure.models.provider import Provider
from deva_cli.infrastructure.desktop.personas import bind_persona, list_personas, selected_desktop_model
from deva_cli.infrastructure.persistence.session import Session
from deva_cli.capabilities.tools import Tools
from deva_cli.infrastructure.mcp_client import McpClient, configured_servers
from deva_cli.application.subagents import Subagents
from deva_cli.infrastructure.persistence.checkpoints import rollback_files
from deva_cli.core.attachments import attach_prompt
from deva_cli.application.runtime import refresh_runtime, share_turn


def positive(value):
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("must be positive")
    return number


def parser():
    result = argparse.ArgumentParser(description="Deva standalone Python CLI")
    result.add_argument("prompt", nargs="?", help="one-shot prompt; omit for interactive chat")
    result.add_argument("--attach", type=Path, action="append", default=[], help="attach a workspace image, PDF, text or path; repeatable")
    result.add_argument("--workspace", type=Path, default=Path.cwd())
    result.add_argument("--model", default=os.environ.get("DEVA_MODEL"))
    result.add_argument("--adapter", choices=("openai", "anthropic", "responses"))
    result.add_argument("--max-output", type=positive, help="maximum model output tokens")
    result.add_argument("--base-url", default=os.environ.get("OPENAI_BASE_URL"))
    result.add_argument("--deva-home", type=Path, default=os.environ.get("DEVA_HOME"),
                        help="read desktop data from this directory (or DEVA_HOME)")
    result.add_argument("--desktop-model", help="desktop providerId:modelId; default is activeModelId")
    result.add_argument("--desktop-user-data", type=Path, help="Electron userData directory containing Local State (legacy Windows credentials)")
    result.add_argument("--credential-app", help="original Electron app name for legacy OS keychain entries")
    result.add_argument("--persona", help="desktop persona ID, bound to this CLI session")
    result.add_argument("--list-personas", action="store_true")
    result.add_argument("--mcp", action="store_true", help="connect enabled desktop MCP servers allowed for the current persona")
    result.add_argument("--browser", action="store_true", help="enable the optional headless Chromium browser tool")
    result.add_argument("--desktop-write-offline", action="store_true",
                        help="enable approved memory writes; asserts desktop and other non-CLI writers are stopped")
    result.add_argument("--desktop-live", action="store_true", help="use running desktop storage service and refresh its caches on writes")
    result.add_argument("--list-desktop-sessions", action="store_true")
    result.add_argument("--list-tasks", action="store_true", help="list desktop scheduled tasks")
    result.add_argument("--run-due-tasks", action="store_true", help="run one offline pass of due desktop tasks; requires --yes")
    result.add_argument("--sync-desktop-session", metavar="CLI_SESSION_ID",
                        help="append imported CLI session changes to its desktop source, offline only")
    result.add_argument("--exchange-desktop-session", metavar="CLI_SESSION_ID",
                        help="pull desktop changes and push CLI changes, or export a new CLI session; requires offline or live mode")
    result.add_argument("--import-desktop-session", metavar="ID", help="import supported context into a new CLI session")
    result.add_argument("--resume", metavar="SESSION_ID")
    result.add_argument("--list-checkpoints", action="store_true", help="list file tool checkpoints; requires --resume")
    result.add_argument("--rollback-files", metavar="TOOL_CALL_ID", help="restore file-tool changes from this checkpoint onward; requires --resume")
    result.add_argument("--list-sessions", action="store_true")
    result.add_argument("--yes", action="store_true", help="approve writes, unsandboxed commands, MCP calls and requested rollback")
    result.add_argument("--max-steps", type=positive, default=20)
    result.add_argument("--timeout", type=positive, default=120, help="model request timeout in seconds")
    result.add_argument("--stream", action="store_true", help="print model text as it arrives")
    result.add_argument("--context-budget", type=positive,
                        help="approximate input token budget; compact older context automatically")
    result.add_argument("--command-timeout", type=positive, default=60)
    return result


def approval(name, args, auto=False):
    print(f"[tool] {name}: {json.dumps(args, ensure_ascii=False)}", file=sys.stderr)
    if auto:
        return True
    if not sys.stdin.isatty():
        return False
    print("Allow this operation? [y/N] ", end="", file=sys.stderr, flush=True)
    return input().strip().lower() in ("y", "yes")


class TerminalOutput:
    def __init__(self):
        self.pending = False

    def __call__(self, text):
        print(text)

    def delta(self, text):
        self.pending = True
        print(text, end="", flush=True)

    def finish(self):
        if self.pending:
            print(flush=True)
            self.pending = False


def main(argv=None, unattended=False):
    arguments = parser()
    args = arguments.parse_args(argv)
    if unattended:
        # Scheduled authorization selects the model; ambient interactive overrides must not change it.
        args.model, args.base_url = None, None
    mcp = None
    browser = None
    children = None
    output = TerminalOutput()
    data_locks = ExitStack()
    try:
        if args.list_sessions:
            root = args.workspace.resolve(strict=True)
            directory = root / ".deva" / "cli" / "sessions"
            if not directory.resolve().is_relative_to(root):
                raise ValueError("session directory escapes workspace")
            for path in sorted(directory.glob("*.json")):
                print(path.stem)
            return 0
        if args.import_desktop_session and args.resume:
            arguments.error("--import-desktop-session and --resume are mutually exclusive")
        desktop = Desktop(args.deva_home) if args.deva_home else None
        if args.desktop_live:
            if not desktop or args.desktop_write_offline:
                arguments.error("--desktop-live requires --deva-home and cannot be combined with --desktop-write-offline")
            from deva_cli.infrastructure.desktop.desktop_live import LiveDesktop
            desktop = LiveDesktop(args.deva_home)
        if desktop:
            from deva_cli.infrastructure.desktop.credentials import Credentials
            desktop.credentials = Credentials(desktop, args.desktop_user_data, args.credential_app)
        if desktop and args.desktop_write_offline:
            data_locks.enter_context(data_home_lock(desktop.home))
        if (args.list_desktop_sessions or args.import_desktop_session or args.desktop_model
                or args.persona or args.list_personas or args.desktop_write_offline or args.sync_desktop_session or args.exchange_desktop_session or args.mcp
                or args.list_tasks or args.run_due_tasks) and not desktop:
            arguments.error("desktop operations require --deva-home or DEVA_HOME")
        if args.list_tasks or args.run_due_tasks:
            from deva_cli.application.tasks import read_tasks, run_due
            from deva_cli.interfaces.task_runner import run_task_cli
            if args.prompt or args.resume or args.import_desktop_session or args.attach:
                arguments.error("task operations are separate from prompt, resume, import and attachments")
            if args.list_tasks:
                print(json.dumps(read_tasks(desktop)["tasks"], ensure_ascii=False))
                return 0
            results = run_due(desktop, lambda task: run_task_cli(task, desktop, args),
                              args.desktop_write_offline, args.yes)
            print(json.dumps(results, ensure_ascii=False))
            return 1 if any(r["status"] in ("error", "unsupported", "aborted") for r in results) else 0
        if args.list_personas:
            for record in list_personas(desktop):
                print(json.dumps({k: v for k, v in record.items() if k != "prompt"}, ensure_ascii=False))
            return 0
        if args.list_desktop_sessions:
            for item in desktop.sessions():
                print(json.dumps(item, ensure_ascii=False))
            return 0
        if args.sync_desktop_session or args.exchange_desktop_session:
            if args.sync_desktop_session and args.exchange_desktop_session:
                arguments.error("choose only one desktop synchronization operation")
            if args.sync_desktop_session and args.desktop_live:
                arguments.error("use --exchange-desktop-session with --desktop-live")
            if args.resume or args.import_desktop_session or args.prompt:
                arguments.error("sync is a separate operation; omit prompt, --resume and --import-desktop-session")
            from deva_cli.infrastructure.desktop.desktop_exchange import exchange_session
            operation = exchange_session if args.exchange_desktop_session else sync_session
            result = operation(desktop, Session(args.workspace, args.exchange_desktop_session or args.sync_desktop_session), args.desktop_write_offline)
            print(json.dumps(result, ensure_ascii=False))
            return 0
        session = Session(args.workspace, args.resume)
        if session.subagent:
            raise ValueError("subagent sessions must be continued with send_to_subagent in their parent session")
        if args.list_checkpoints or args.rollback_files:
            if not args.resume or args.prompt or args.import_desktop_session:
                arguments.error("checkpoint operations require --resume, without prompt or import")
            if args.list_checkpoints:
                print(json.dumps([{k: r[k] for k in ("call_id", "path", "status")} for r in session.checkpoints]))
            else:
                print(json.dumps(rollback_files(session, args.rollback_files,
                    lambda name, values: approval(name, values, args.yes)), ensure_ascii=False))
            return 0
        if args.import_desktop_session:
            import_chat(desktop, args.import_desktop_session, session)
        persona = bind_persona(session, desktop, args.persona)
        selected = selected_desktop_model(desktop, args.desktop_model, session) if desktop and not args.model else {}
        if selected:
            session.desktop_model = selected["provider_id"] + ":" + selected["model"]
        if session.persona and selected:
            session.persona["model"] = selected["provider_id"] + ":" + selected["model"]
        model = args.model or selected.get("model")
        if not model:
            arguments.error("set --model, DEVA_MODEL or --deva-home with a desktop default model")
        if args.base_url and selected:
            arguments.error("--base-url/OPENAI_BASE_URL overrides require an explicit --model")
        adapter = args.adapter or selected.get("adapter") or "openai"
        if args.adapter and selected and args.adapter != selected["adapter"]:
            arguments.error("adapter override requires an explicit --model and --base-url")
        key_name = "ANTHROPIC_API_KEY" if adapter == "anthropic" else "OPENAI_API_KEY"
        api_key = os.environ.get(key_name, "")
        if selected and not api_key:
            api_key = desktop.credentials.get(selected["provider_id"]) or ""
        default_url = "https://api.anthropic.com" if adapter == "anthropic" else "https://api.openai.com/v1"
        provider = Provider(args.base_url or selected.get("base_url") or default_url,
                            model, api_key, args.timeout, selected.get("headers"), adapter,
                            args.max_output or selected.get("max_output"))
        provider.stream_output = args.stream
        provider.context_budget = args.context_budget or selected.get("context_window")
        extensions = Extensions(desktop, session.workspace, persona, (args.desktop_write_offline or args.desktop_live) and not unattended) if desktop else None
        tools = Tools(session.workspace, lambda name, values: approval(name, values, args.yes), args.command_timeout, extensions)
        tools.session = session
        if not unattended and sys.stdin.isatty():
            from deva_cli.interfaces.terminal import terminal_ask
            tools.ask_user = terminal_ask
        if args.browser:
            from deva_cli.capabilities.browser import Browser
            browser = Browser(session, tools.approve)
            tools.browser = browser
        tools.subagents = Subagents(session, provider, tools, args.max_steps)
        children = tools.subagents
        from deva_cli.application.members import Members
        tools.members = Members(session, children, desktop)
        if args.mcp:
            mcp = McpClient(configured_servers(desktop, persona), session.workspace, tools.approve,
                            reserved=[s["function"]["name"] for s in tools.specs()])
            tools.mcp = mcp.start()
        print(f"Session: {session.id}", file=sys.stderr)
        if args.prompt is not None or args.attach or not sys.stdin.isatty():
            prompt = args.prompt if args.prompt is not None else ("" if args.attach and sys.stdin.isatty() else sys.stdin.read())
            if not prompt.strip() and not args.attach:
                raise ValueError("prompt is empty")
            prompt = attach_prompt(session.workspace, prompt, args.attach)
            refresh_runtime(args, desktop, session, provider, tools)
            mcp = tools.mcp
            run_turn(session, provider, tools, prompt, output, args.max_steps)
            share_turn(desktop, session)
            return 0
        print("Deva — /exit, /session, /context, /context NUMBER, /compact", file=sys.stderr)
        while True:
            print("you> ", end="", file=sys.stderr, flush=True)
            try:
                prompt = input().strip()
            except EOFError:
                return 0
            if prompt == "/exit":
                return 0
            if prompt == "/session":
                print(session.id)
            elif prompt == "/context" or prompt.startswith("/context ") or prompt == "/compact":
                from deva_cli.core.context import active_history, context_breakdown, prepare_context
                from deva_cli.core.agent import build_system
                try:
                    if prompt.startswith("/context "):
                        value = positive(prompt.split(maxsplit=1)[1])
                        args.context_budget = provider.context_budget = value
                    refresh_runtime(args, desktop, session, provider, tools)
                    system = build_system(session)
                    if tools.extensions:
                        system["content"] += tools.extensions.context()
                    with session.turn_lock():
                        if prompt == "/compact":
                            prepare_context(session, provider, system, tools.specs(), force=True)
                        breakdown = context_breakdown(system, tools.specs(), active_history(session))
                        print(json.dumps({"estimated": True, "budget": provider.context_budget,
                                          "used": sum(breakdown.values()), "breakdown": breakdown}, ensure_ascii=False))
                except (RuntimeError, OSError, ValueError, argparse.ArgumentTypeError) as exc:
                    print(f"Error: {exc}", file=sys.stderr)
            elif prompt:
                try:
                    refresh_runtime(args, desktop, session, provider, tools)
                    mcp = tools.mcp
                    run_turn(session, provider, tools, prompt, output, args.max_steps)
                    share_turn(desktop, session)
                except (RuntimeError, OSError, ValueError) as exc:
                    output.finish()
                    print(f"Error: {exc}", file=sys.stderr)
    except KeyboardInterrupt:
        print("\nInterrupted; session saved when available.", file=sys.stderr)
        return 130
    except (RuntimeError, OSError, ValueError, KeyError, TypeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    finally:
        output.finish()
        try:
            try:
                if children:
                    children.close()
            finally:
                if browser:
                    browser.close()
        finally:
            try:
                if mcp:
                    mcp.close()
            finally:
                data_locks.close()
    return 0
