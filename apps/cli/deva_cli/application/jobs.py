"""Concurrent child turns; only the parent thread approves operations and edits parent history."""
from concurrent.futures import ThreadPoolExecutor
from copy import copy, deepcopy
import json
from queue import Queue, Empty
from threading import Event
import time

from deva_cli.core.agent import run_turn
from deva_cli.infrastructure.persistence.session import Session
from deva_cli.capabilities.tools import Tools


class ApprovalRequest:
    def __init__(self, name, arguments, cancel=None):
        self.name, self.arguments = name, arguments
        self.ready, self.allowed = Event(), False
        self.cancel, self.answer, self.owner = cancel, None, None


class JobTools(Tools):
    def __init__(self, original, session, approve, allowed, cancel):
        super().__init__(session.workspace, approve, original.command_timeout)
        self.session, self.allowed, self.cancelled = session, set(allowed), cancel
        self.remote = original.mcp
        self.member_tools = None
        self.browser_enabled = bool(original.browser)
        if original.extensions:
            from deva_cli.infrastructure.desktop.extensions import Extensions
            persona = original.extensions.persona
            if session.subagent.get("agent") == "member":
                from deva_cli.infrastructure.desktop.personas import load_persona
                persona = load_persona(original.extensions.desktop, session.persona["id"]) if session.persona else None
            self.extensions = Extensions(original.extensions.desktop, session.workspace, persona)

    def specs(self):
        specs = super().specs() + (self.remote.specs if self.remote else [])
        if self.member_tools:
            specs += self.member_tools.specs
        return [s for s in specs if s["function"]["name"] in self.allowed]

    def execute(self, name, arguments, call_id=None):
        if self.cancelled.is_set():
            return "Task cancelled; operation was not executed."
        if name not in self.allowed:
            return "Tool error: tool unavailable to this child"
        try:
            if self.member_tools and name in self.member_tools.names:
                return self.member_tools.execute(name, arguments)
            if self.remote and name in self.remote.routes:
                return self.remote.call(name, arguments, approve=self.approve)
        except (ValueError, OSError, TypeError, RuntimeError, KeyError) as error:
            return "Tool error: " + str(error)
        return super().execute(name, arguments, call_id)


class Jobs:
    def __init__(self, parent, provider, tools, max_steps):
        self.parent, self.provider, self.tools, self.max_steps = parent, provider, tools, max_steps
        self.pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="deva-child")
        self.active, self.approvals = {}, Queue()
        self.member_inboxes, self.member_events = {}, Queue()
        self.closed = False
        for record in parent.jobs.values():
            if record["status"] in ("running", "queued", "cancelling"):
                record["status"] = "interrupted"
                record["result"] = "Previous process ended; execution outcome may be unknown. Inspect before continuing."
                try:
                    child = Session(record.get("workspace", parent.workspace), record["id"])
                except (OSError, ValueError):
                    continue
                if child.subagent.get("job_owner") == record.get("owner"):
                    if child.subagent.get("status") in ("done", "error", "stopped"):
                        record.update(status=child.subagent["status"], result=child.subagent["result"])
                    self.member_result(record, child)

    def launch(self, child, prompt, owner, kind="subagent", member_tools=None, report=True):
        if child.id in self.active:
            raise ValueError("child is busy; wait for completion before continuing")
        cancel = Event()
        record = {"id": child.id, "workspace": str(child.workspace), "status": "queued", "kind": kind,
                  "owner": owner, "report": report, "started_at": time.time(), "delivered": False,
                  "checkpoint_start": len(child.checkpoints)}
        def approve(name, arguments):
            request = ApprovalRequest(name, arguments, cancel)
            self.approvals.put(request)
            while not request.ready.wait(0.1):
                if cancel.is_set():
                    return False
            return request.allowed and not cancel.is_set()
        child_tools = JobTools(self.tools, child, approve, child.subagent["tools"], cancel)
        child_tools.member_tools = member_tools
        if member_tools and self.tools.ask_user:
            def ask(items):
                request = ApprovalRequest("ask_user", items, cancel)
                request.owner = next((m["name"] for m in self.parent.members if m.get("cliSessionId") == child.id), child.id)
                self.approvals.put(request)
                while not request.ready.wait(0.1):
                    if cancel.is_set():
                        return None
                return request.answer if not cancel.is_set() else None
            child_tools.ask_user = ask
        # Provider has no transport/session mutation; a copy isolates future per-child settings.
        provider = copy(self.provider)
        child.subagent.update(job_owner=owner, status="queued")
        child.save()
        self.parent.jobs[child.id] = record
        self.parent.save()
        if member_tools:
            self.member_inboxes[child.id] = member_tools.inbox
        future = self.pool.submit(self.run, child, provider, child_tools, prompt, cancel)
        self.active[child.id] = (future, cancel, record)
        return {"id": child.id, "status": "running", "background": True}

    def run(self, child, provider, tools, prompt, cancel):
        output = []
        child.subagent["status"] = "running"
        child.save()
        try:
            if tools.browser_enabled and "browser" in tools.allowed:
                from deva_cli.capabilities.browser import Browser
                tools.browser = Browser(child, tools.approve)
            run_turn(child, provider, tools, prompt, output.append, self.max_steps, child.subagent.get("system"))
            status, result = "done", output[-1] if output else "No textual conclusion."
        except Exception as error:
            status, result = "error", f"Child incomplete: {type(error).__name__}: {error}"
        finally:
            if tools.browser:
                tools.browser.close()
        if cancel.is_set():
            status, result = "stopped", "Child stopped; inspect partial file and tool changes."
        child.subagent.update(status=status, result=result)
        child.save()
        return status, result, child

    def pump(self, allow=True):
        while True:
            try:
                request = self.approvals.get_nowait()
            except Empty:
                break
            try:
                if not allow or (request.cancel and request.cancel.is_set()):
                    continue
                if request.name == "ask_user":
                    if self.tools.ask_user:
                        request.answer = self.tools.ask_user(request.arguments, owner=request.owner)
                else:
                    request.allowed = self.tools.approve(request.name, request.arguments)
            finally:
                request.ready.set()

    def insert_member(self, ident, item):
        inbox = self.member_inboxes.get(ident)
        if inbox is not None:
            inbox.put(item)

    def collect(self, wait=False, on_event=None):
        def events():
            if on_event is None:
                return
            while True:
                try:
                    on_event(self.member_events.get_nowait())
                except Empty:
                    return
        if wait:
            while any(not f.done() for f, _, _ in self.active.values()):
                self.pump()
                events()
                Event().wait(0.02)
        self.pump()
        events()
        notices = []
        for ident, (future, cancel, record) in list(self.active.items()):
            if not future.done():
                continue
            child = None
            try:
                status, result, child = future.result()
                # Child journals remain authoritative; parent stores rollback references after completion.
                for checkpoint in child.checkpoints[record["checkpoint_start"]:]:
                    key = json.dumps(checkpoint, sort_keys=True)
                    if key in record.get("checkpoint_keys", []):
                        continue
                    path = child.workspace / checkpoint["path"]
                    if path.is_relative_to(self.parent.workspace):
                        item = deepcopy(checkpoint)
                        item.update(path=str(path.relative_to(self.parent.workspace)), call_id=record["owner"])
                        self.parent.checkpoints.append(item)
                    record.setdefault("checkpoint_keys", []).append(key)
            except Exception as error:
                status, result = "error", f"Child result unavailable: {type(error).__name__}"
            record.update(status=status, result=result, finished_at=time.time())
            self.parent.checkpoints.sort(key=lambda item: item.get("at", 0))
            if child is not None:
                self.member_result(record, child)
            del self.active[ident]
            self.member_inboxes.pop(ident, None)
            notices.append(record)
        if notices:
            self.parent.save()
        return notices

    @staticmethod
    def member_result(record, child):
        if record["kind"] != "member":
            return
        tasks = child.subagent.get("open_tasks", [])
        record["report"] = bool(child.subagent.get("report_reason")) or any(t["reportToMe"] for t in tasks)
        record["report_reason"] = child.subagent.get("report_reason")
        record["task"] = "、".join(t["task"] for t in tasks)
        record["reports"] = child.subagent.get("reports", [])
        record["accepted_tasks"] = child.subagent.get("accepted_task_ids", [])

    def stop(self, ident):
        running = self.active.get(ident)
        if running:
            running[1].set()
            running[2]["status"] = "cancelling"
            self.parent.save()
        return {"id": ident, "status": "cancelling" if running else self.parent.jobs.get(ident, {}).get("status", "unknown")}

    def close(self):
        if self.closed:
            return
        self.closed = True
        for _, cancel, _ in self.active.values():
            cancel.set()
        self.pump(allow=False)
        self.pool.shutdown(wait=True, cancel_futures=False)
        self.collect()
