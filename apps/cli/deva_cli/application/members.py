"""Persistent project members backed by independent CLI sessions and background jobs."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
from queue import Queue, Empty
import time

from deva_cli.infrastructure.desktop.desktop import import_chat
from deva_cli.infrastructure.persistence.session import Session
from deva_cli.application.subagents import EXCLUDED, spec

SPECS = [
    spec("create_member", "Create a persistent project member with its own folder and context. At most ten active members.",
         {k: {"type": "string"} for k in ("name", "folder", "duty")}, ["name", "duty"]),
    spec("member_send", "Assign a task to a member in the background. Busy members receive it between tool batches. Results are delivered automatically.",
         {**{k: {"type": "string"} for k in ("member", "task", "message")}, "report_to_me": {"type": "boolean"}},
         ["member", "task", "message"]),
    spec("member_status", "Read member status and latest conclusion without starting another task.",
         {"member": {"type": "string"}}, []),
    spec("member_stop", "Stop the named member's active task; preserve its history and partial changes.",
         {"member": {"type": "string"}}, ["member"]),
]
CHILD_SPECS = [
    spec("read_main", "Read the main conversation text. before selects earlier rounds; round and offset read one round.",
         {k: {"type": "integer", "minimum": 0} for k in ("before", "round", "offset")}, []),
    spec("report_to_main", "Ask the main agent to handle your final conclusion when this task ends.",
         {"reason": {"type": "string"}}, ["reason"]),
    spec("reply_task", "Deliver one assigned task's conclusion while continuing other work. Requires at least two delivered tasks; do not repeat this conclusion later.",
         {k: {"type": "string"} for k in ("task", "conclusion")}, ["task", "conclusion"]),
]


def validate(specs, name, arguments):
    args = json.loads(arguments)
    schema = next(s["function"]["parameters"] for s in specs if s["function"]["name"] == name)
    if not isinstance(args, dict) or set(args) - set(schema["properties"]) or not set(schema["required"]) <= set(args):
        raise ValueError("arguments must match member schema")
    for key, value in args.items():
        expected = {"string": str, "boolean": bool, "integer": int}[schema["properties"][key]["type"]]
        if type(value) is not expected:
            raise ValueError("invalid member argument type")
        if expected is int and value < 0:
            raise ValueError("member paging offsets must not be negative")
    return args


class MemberTools:
    specs = CHILD_SPECS
    names = {s["function"]["name"] for s in CHILD_SPECS}

    def __init__(self, parent, child, events=None):
        self.parent, self.child = parent, child
        self.inbox, self.events = Queue(), events

    def insert_pending(self):
        inserted = False
        while True:
            try:
                item = self.inbox.get_nowait()
            except Empty:
                return inserted
            self.child.messages.append({"role": "user", "content": task_message(item["args"], inserted=True)})
            self.child.subagent.setdefault("open_tasks", []).append(dispatch(item["args"], item["call_id"], self.parent.id))
            self.child.subagent.setdefault("accepted_task_ids", []).append(item["call_id"])
            self.child.save()
            self.events.put({"kind": "accepted", "id": self.child.id, "toolUseId": item["call_id"]})
            inserted = True

    def execute(self, name, arguments):
        args = validate(self.specs, name, arguments)
        if name == "read_main":
            rounds = []
            for message in deepcopy(self.parent.messages[:]):
                text = message.get("content")
                if not isinstance(text, str) or message["role"] not in ("user", "assistant") or message.get("tool_calls"):
                    continue
                if text.startswith("⟦deva:"):
                    continue
                if message["role"] == "user" or not rounds:
                    rounds.append([])
                rounds[-1].append(message["role"] + ": " + text)
            if "round" in args:
                number = args["round"]
                if not 1 <= number <= len(rounds):
                    raise ValueError("round is out of range")
                text = "\n".join(rounds[number - 1])
                offset = args.get("offset", 0)
                return json.dumps({"round": number, "text": text[offset:offset + 12000],
                                   "nextOffset": offset + 12000 if len(text) > offset + 12000 else None})
            end = min(len(rounds), args.get("before", len(rounds) + 1) - 1)
            return json.dumps([{"round": i + 1, "text": "\n".join(rounds[i])[:3000]}
                               for i in range(max(0, end - 3), end)], ensure_ascii=False)
        if name == "report_to_main":
            self.child.subagent["report_reason"] = args["reason"]
        else:
            tasks = self.child.subagent.get("open_tasks", [])
            if len(tasks) < 2:
                raise ValueError("only one task remains; return its conclusion as the final response")
            normalize = lambda value: "".join(value.split()).casefold()
            task = next((task for task in tasks if normalize(task["task"]) == normalize(args["task"].strip("「」"))), None)
            if not task or not args["conclusion"].strip():
                raise ValueError("reply_task requires a delivered task title and a nonempty conclusion")
            reports = self.child.subagent.setdefault("reports", [])
            report = {**args, "toolUseId": task["toolUseId"], "reportToMe": task["reportToMe"]}
            reports.append(report)
            tasks.remove(task)
        self.child.save()
        if name == "reply_task" and self.events is not None:
            self.events.put({"kind": "report", "id": self.child.id, **report})
        return "Recorded for delivery to the main conversation; continue the remaining tasks."


def task_message(args, inserted=False):
    text = "⟦deva:member-task⟧【主智能体派来的任务】" + args["task"] + "\n\n【任务说明】\n" + args["message"]
    if inserted:
        text += "\n\n【插入说明】这项任务是在工作中插入的；独立任务完成后用 reply_task 交差，相关补充合并到最终回复。"
    return text


def dispatch(args, call_id, parent_id):
    return {"toolUseId": call_id, "reportToMe": args.get("report_to_me", False), "group": parent_id, "task": args["task"]}


class Members:
    specs = SPECS
    names = {s["function"]["name"] for s in SPECS}

    def __init__(self, parent, subagents, desktop=None):
        self.parent, self.subagents, self.desktop = parent, subagents, desktop
        subagents.members = self

    def active(self):
        return [m for m in self.parent.members if not m.get("removed")]

    def find(self, name):
        found = next((m for m in self.active() if m["name"].casefold() == name.strip().lstrip("@").casefold()), None)
        if not found:
            raise ValueError("member not found")
        return found

    def execute(self, name, arguments, call_id):
        args = validate(self.specs, name, arguments)
        if name == "create_member":
            return json.dumps(self.create(args, call_id), ensure_ascii=False)
        if name == "member_status":
            members = [self.find(args["member"])] if args.get("member") else self.active()
            return json.dumps([{**m, "run": self.parent.jobs.get(m.get("cliSessionId", m["sessionId"]))} for m in members], ensure_ascii=False)
        member = self.find(args["member"])
        ident = member.get("cliSessionId", member["sessionId"])
        if name == "member_stop":
            member["openTasks"] = []
            member["cliQueue"] = []
            self.parent.save()
            return json.dumps(self.subagents.jobs.stop(ident))
        if ident in self.subagents.jobs.active:
            item = {"args": args, "call_id": call_id}
            member.setdefault("cliQueue", []).append(item)
            member.setdefault("openTasks", []).append(dispatch(args, call_id, self.parent.id))
            self.parent.save()
            self.subagents.jobs.insert_member(ident, item)
            return json.dumps({"id": ident, "status": "pending_insertion", "task": args["task"]})
        return json.dumps(self.send(member, args, call_id), ensure_ascii=False)

    def create(self, args, call_id):
        name, duty = args["name"].strip(), args["duty"].strip()
        if not name or not duty or len(self.active()) >= 10 or any(m["name"].casefold() == name.casefold() for m in self.active()):
            raise ValueError("member name/duty must be nonempty and unique; at most ten members")
        if not call_id:
            raise ValueError("member creation requires a tool ID")
        if not self.subagents.tools.approve("create_member", args):
            raise ValueError("member creation denied")
        root = (self.parent.workspace / args.get("folder", ".")).resolve()
        root.mkdir(parents=True, exist_ok=True)
        ident = "member-" + hashlib.sha256((self.parent.id + ":" + call_id).encode()).hexdigest()[:24]
        member = {"sessionId": ident, "cliSessionId": ident, "name": name, "duty": duty, "root": str(root),
                  "personaId": "general", "origin": "created", "addedAt": int(time.time() * 1000)}
        self.child(member, create=True)
        self.parent.members.append(member)
        self.parent.save()
        return member

    def child(self, member, create=False):
        root = Path(member.get("root") or self.parent.workspace).resolve(strict=True)
        ident = member.get("cliSessionId")
        if not ident:
            ident = "member-" + hashlib.sha256((self.parent.id + ":" + member["sessionId"]).encode()).hexdigest()[:24]
            member["cliSessionId"] = ident
        path = root / ".deva/cli/sessions" / (ident + ".json")
        if path.exists():
            return Session(root, ident)
        child = Session(root)
        child.id, child.path = ident, path
        if not create:
            if not self.desktop:
                raise ValueError("desktop member requires its original --deva-home")
            import_chat(self.desktop, member["sessionId"], child, member=True)
        prompt = f"You are project member {member['name']}. Responsibility: {member['duty']}. Work in {root}. "
        prompt += "Follow workspace AGENTS.md, keep independent context and report conclusions with evidence."
        if self.desktop:
            from deva_cli.infrastructure.desktop.personas import bind_persona
            try:
                persona = bind_persona(child, self.desktop, member.get("personaId", "general"))
                prompt += "\n" + persona["prompt"]
            except FileNotFoundError:
                pass
        instructions = root / "AGENTS.md"
        if instructions.is_file():
            prompt += "\n" + instructions.read_text(encoding="utf-8")
        names = {s["function"]["name"] for s in self.subagents.tools.specs()} - EXCLUDED
        names |= MemberTools.names
        if self.subagents.tools.ask_user:
            names.add("ask_user")
        child.subagent = {"parent": self.parent.id, "agent": "member", "system": prompt,
                          "tools": sorted(names), "desktop_id": member["sessionId"],
                          "desktop_parent": (self.parent.desktop_origin or {}).get("id", self.parent.id)}
        child.save()
        return child

    def send(self, member, args, call_id):
        child = self.child(member)
        names = set(child.subagent["tools"])
        if self.subagents.tools.ask_user:
            names.add("ask_user")
        else:
            names.discard("ask_user")
        child.subagent["tools"] = sorted(names)
        offline = bool(self.subagents.tools.extensions and self.subagents.tools.extensions.allow_memory_write)
        if self.desktop and child.desktop_origin and (offline or getattr(self.desktop, "live", False)):
            from deva_cli.infrastructure.desktop.desktop_exchange import exchange_session
            exchange_session(self.desktop, child, offline)
        child.subagent.pop("report_reason", None)
        child.subagent["reports"] = []
        child.subagent["open_tasks"] = [dispatch(args, call_id, self.parent.id)]
        child.subagent["accepted_task_ids"] = [call_id]
        tools = MemberTools(self.parent, child, self.subagents.jobs.member_events)
        prompt = task_message(args)
        if not child.messages:
            prompt += "\n\n【主对话最近几轮】\n" + tools.execute("read_main", "{}")
        member["task"] = args["task"]
        member["openTasks"] = [dispatch(args, call_id, self.parent.id)]
        return self.subagents.jobs.launch(child, prompt, call_id, "member", tools, args.get("report_to_me", False))

    def event(self, event):
        member = next((m for m in self.parent.members if m.get("cliSessionId") == event["id"]), None)
        if not member:
            return False
        if event["kind"] == "accepted":
            member["cliQueue"] = [item for item in member.get("cliQueue", []) if item["call_id"] != event["toolUseId"]]
            self.parent.save()
            return False
        record = self.parent.jobs[event["id"]]
        delivered = record.setdefault("delivered_reports", [])
        if event["toolUseId"] in delivered:
            return False
        needs_model = self.subagents.append_conclusion(record, member, event["conclusion"], event["task"], event["reportToMe"])
        delivered.append(event["toolUseId"])
        member["openTasks"] = [task for task in member.get("openTasks", []) if task["toolUseId"] != event["toolUseId"]]
        member["last"] = {"text": event["conclusion"], "status": "done", "task": event["task"], "at": int(time.time() * 1000)}
        self.parent.save()
        return needs_model

    def completed(self, record):
        member = next((m for m in self.parent.members if m.get("cliSessionId", m["sessionId"]) == record["id"]), None)
        if member:
            member["cliQueue"] = [item for item in member.get("cliQueue", [])
                                  if item["call_id"] not in record.get("accepted_tasks", [])]
            member["last"] = {"text": record.get("result", ""), "status": {"error": "failed", "interrupted": "failed"}.get(record["status"], record["status"]),
                              "at": int(time.time() * 1000), "task": member.get("task")}
            if record["status"] == "done":
                member["openTasks"] = []
            queued = member.get("cliQueue", [])
            if queued and record["status"] == "done" and not self.subagents.jobs.closed:
                next_task = queued.pop(0)
                self.send(member, next_task["args"], next_task["call_id"])
