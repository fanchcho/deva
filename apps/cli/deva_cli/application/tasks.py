"""Offline one-pass desktop scheduler; an external timer may invoke it repeatedly."""
import json
import time

from deva_cli.core.schedule import next_run
from deva_cli.infrastructure.persistence.storage import atomic_json, file_lock, read_bytes
from deva_cli.infrastructure.persistence.data_lock import desktop_writer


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
