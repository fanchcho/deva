"""Scheduled-task terminal adapter."""
import io
import time
from contextlib import redirect_stdout
from deva_cli.infrastructure.persistence.storage import atomic_json, file_lock

def run_task_cli(task, desktop, args):
    """Reuse the normal CLI model, persona, approval and storage paths."""
    from deva_cli.interfaces.cli import main
    from deva_cli.infrastructure.desktop.desktop import import_chat
    from deva_cli.infrastructure.desktop.desktop_sync import sync_session
    from deva_cli.infrastructure.persistence.session import Session

    ident = task["sessionId"]
    session = Session(args.workspace)
    source = desktop.home / "data/chats" / (ident + ".json")
    # Validate identity before using it in a filesystem path.
    import re
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", ident):
        raise ValueError("invalid task session ID")
    cli_path = session.path.with_name(ident + ".json")
    if not cli_path.resolve().is_relative_to(session.workspace):
        raise ValueError("task session path escapes workspace")
    if cli_path.exists():
        session = Session(args.workspace, ident)
        if session.subagent or not session.desktop_origin or session.desktop_origin.get("id") != ident:
            raise ValueError("task session ID collides with unrelated CLI session")
        sync_session(desktop, session, True)  # Preflight the old source before executing side effects.
    else:
        if not source.resolve().is_relative_to(desktop.home):
            raise ValueError("task source escapes DEVA_HOME")
        if not source.exists():
            timestamp = int(time.time() * 1000)
            with file_lock(source):
                if not source.exists():
                    atomic_json(source, {"id": ident, "title": task["title"], "messages": [],
                        "createdAt": timestamp, "updatedAt": timestamp, "focusRoot": str(session.workspace),
                        "personaId": task.get("auth", {}).get("personaId") or (
                            "general" if (desktop.home / "personas/general.md").exists() else None)})
        session.id, session.path = ident, cli_path
        import_chat(desktop, ident, session)
        session.save()
    auth = task.get("auth", {})
    if auth.get("personaId") and (not session.persona or session.persona["id"] != auth["personaId"]):
        raise ValueError("task persona differs from persisted session; inspect binding before running")
    if not auth.get("personaId") and session.persona and session.persona["id"] != "general":
        raise ValueError("task default persona differs from persisted session; inspect binding before running")
    argv = ["--workspace", str(session.workspace), "--deva-home", str(desktop.home), "--resume", ident,
            "--yes", "--desktop-write-offline", "--max-steps", str(args.max_steps),
            "--timeout", str(args.timeout), "--command-timeout", str(args.command_timeout)]
    if auth.get("modelRef"):
        argv += ["--desktop-model", auth["modelRef"]]
    else:
        model = desktop.model()
        argv += ["--desktop-model", model["provider_id"] + ":" + model["model"]]
    if args.mcp:
        argv += ["--mcp"]
    if args.browser:
        argv += ["--browser"]
    if getattr(args, "desktop_user_data", None):
        argv += ["--desktop-user-data", str(args.desktop_user_data)]
    if getattr(args, "credential_app", None):
        argv += ["--credential-app", args.credential_app]
    if args.context_budget:
        argv += ["--context-budget", str(args.context_budget)]
    argv += ["--", task["prompt"]]
    with redirect_stdout(io.StringIO()):
        code = main(argv, unattended=True)
    current = Session(args.workspace, ident)
    sync_session(desktop, current, True)
    if code == 130:
        raise KeyboardInterrupt
    if code:
        raise RuntimeError("task CLI turn failed; inspect its saved session")
    return next((m["content"] for m in reversed(current.messages) if m["role"] == "assistant" and m.get("content")), "")
