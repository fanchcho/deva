"""Offline one-pass desktop scheduler; an external timer may invoke it repeatedly."""
import json
import io
from contextlib import redirect_stdout
import time

from .schedule import next_run
from .storage import atomic_json, file_lock, read_bytes
from .data_lock import desktop_writer


def task_path(desktop):
    path = desktop.home / "tasks.json"
    if not path.resolve().is_relative_to(desktop.home):
        raise ValueError("tasks path escapes DEVA_HOME")
    return path


def read_tasks(desktop):
    data = json.loads(task_path(desktop).read_bytes())
    if data.get("version") != 1 or not isinstance(data.get("tasks"), list):
        raise ValueError("unsupported desktop tasks file")
    ids = [t["id"] for t in data["tasks"]]
    if len(set(ids)) != len(ids):
        raise ValueError("duplicate desktop task ID")
    return data


@desktop_writer
def run_due(desktop, runner, offline, authorized, now=None):
    if not offline or not authorized:
        raise ValueError("task execution requires --desktop-write-offline and --yes; stop desktop scheduling first")
    path = task_path(desktop)
    now = now if now is not None else int(time.time() * 1000)
    output = []
    with file_lock(path):
        revision = read_bytes(path)
        data = read_tasks(desktop)

        def save():
            nonlocal revision
            if read_bytes(path) != revision:
                raise RuntimeError("tasks changed during execution; inspect run outcome before retrying")
            revision = atomic_json(path, data)

        for task in data["tasks"]:
            if task.get("_cliRun"):
                task["status"], task["nextRunAt"] = "error", None
                task.setdefault("runs", []).append({"firedAt": task["_cliRun"]["firedAt"],
                    "finishedAt": now, "status": "aborted", "summary": "CLI interrupted; execution outcome unknown. Inspect before resuming."})
                task["runs"] = task["runs"][-50:]
                task.pop("_cliRun")
                task["updatedAt"] = now
                save()
                output.append({"id": task["id"], "status": "aborted"})
                continue
            due = task.get("nextRunAt")
            if task.get("status") != "active" or due is None or due > now:
                continue
            # Do not bypass the desktop's decision or handoff contracts.
            if (task.get("decision") or {}).get("enabled") or task.get("ownerSessionId"):
                output.append({"id": task["id"], "status": "unsupported", "reason": "decision or owner handoff requires desktop"})
                continue
            next_run(task["schedule"], now)  # Validate before claiming a trigger.
            missed, cursor = 0, due
            for _ in range(1000):
                value = next_run(task["schedule"], cursor)
                if value is None or value > now:
                    break
                missed, cursor = missed + 1, value
            task["_cliRun"] = {"firedAt": now, "scheduledAt": due}
            save()
            interrupted = False
            try:
                summary = runner(task)
                result = {"firedAt": now, "status": "ok", "summary": summary.split("\n")[0][:200]}
            except KeyboardInterrupt:
                interrupted = True
                result = {"firedAt": now, "status": "aborted", "summary": "CLI interrupted; inspect partial work."}
            except Exception as exc:
                result = {"firedAt": now, "status": "error", "error": str(exc)}
            finished = int(time.time() * 1000)
            result["finishedAt"] = finished
            if missed:
                task.setdefault("runs", []).append({"firedAt": now, "finishedAt": now, "status": "skipped",
                    "summary": f"Missed {missed} additional triggers; ran once."})
            task.setdefault("runs", []).append(result)
            task["runs"] = task["runs"][-50:]
            errors = 0 if result["status"] == "ok" else task.get("consecutiveErrors", 0) + (result["status"] == "error")
            task["consecutiveErrors"] = errors
            task["lastRunAt"], task["updatedAt"] = now, finished
            if task["schedule"]["kind"] == "once":
                task["status"] = "error" if result["status"] == "error" else "completed"
                task["nextRunAt"] = None
            elif errors >= 5:
                task["status"], task["nextRunAt"] = "error", None
            else:
                task["nextRunAt"] = next_run(task["schedule"], max(now, finished))
                task["status"] = "active" if task["nextRunAt"] is not None else "completed"
            task.pop("_cliRun")
            save()
            output.append({"id": task["id"], **result})
            if interrupted:
                raise KeyboardInterrupt
    return output


def run_task_cli(task, desktop, args):
    """Reuse the normal CLI model, persona, approval and storage paths."""
    from .cli import main
    from .desktop import import_chat
    from .desktop_sync import sync_session
    from .session import Session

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
