"""Live storage transport. Desktop owns writes, updates its caches and notifies its UI."""
import json
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener, ProxyHandler
from uuid import uuid4

from deva_cli.infrastructure.desktop.desktop import Desktop, convert_messages
from deva_cli.infrastructure.desktop.desktop_sync import desktop_messages, messages_digest
from deva_cli.infrastructure.desktop.collaboration_store import portable_members, merge_member_locations


class LiveDesktop(Desktop):
    live = True

    def call(self, operation, **input):
        try:
            descriptor = super().read(".cli-bridge.json")
        except FileNotFoundError:
            raise RuntimeError("desktop bridge unavailable: stock main does not enable --desktop-live; use offline mode after closing desktop or explicitly integrate the CLI bridge") from None
        port, token = descriptor.get("port"), descriptor.get("token")
        if (descriptor.get("version") != 1 or not isinstance(port, int) or not 0 < port < 65536
                or not isinstance(token, str) or len(token) != 64):
            raise ValueError("invalid desktop bridge descriptor")
        request = Request(f"http://127.0.0.1:{port}/", method="POST",
                          data=json.dumps({"operation": operation, "input": input}).encode(),
                          headers={"Content-Type": "application/json", "Authorization": "Bearer " + token})
        try:
            # Local credentials must never pass through environment-configured proxies.
            with build_opener(ProxyHandler({})).open(request, timeout=30) as response:
                return json.load(response)["result"]
        except HTTPError as exc:
            with exc:
                message = json.loads(exc.read()).get("error", "desktop operation rejected")
            raise RuntimeError(message) from None
        except (URLError, OSError):
            raise RuntimeError("desktop bridge unavailable; keep session and retry after desktop starts") from None

    def read(self, relative):
        name = str(relative)
        if name in ("config.json", "mcp.json", "tasks.json", "memory.json") or name.endswith("/memory.json"):
            result = self.call("read", path=name)
            if result is None:
                raise FileNotFoundError(name)
            return result
        return super().read(relative)

    def snapshot(self, ident):
        result = self.call("snapshot", id=ident)
        return result["data"], result["revision"]

    def chat(self, ident):
        return self.snapshot(ident)[0]

    def sessions(self):
        return iter(self.call("sessions"))


def live_exchange(desktop, session):
    with session.turn_lock():
        origin = session.desktop_origin
        if origin and origin["home"] != str(desktop.home):
            raise ValueError("session belongs to another desktop home")
        if origin and origin.get("sync_pending"):
            raise ValueError("complete interrupted offline sync before switching to live storage")
        pending = session.export_pending
        if pending:
            if pending.get("transport") != "live" or pending["home"] != str(desktop.home):
                raise ValueError("complete the original interrupted exchange first")
            if messages_digest(session.messages) != pending["prefix_digest"]:
                raise ValueError("CLI history changed during interrupted exchange")
            result = desktop.call("write", **pending["request"])
            return finish_live(session, desktop, result, pending)
        if origin:
            source, revision = desktop.snapshot(origin["id"])
            count = origin["synced_count"]
            if messages_digest(session.messages[:count]) != origin["prefix_digest"]:
                raise ValueError("previously synchronized CLI history was modified")
            if revision != origin["source_digest"]:
                remote = convert_messages(source["messages"], desktop)
                members_changed = messages_digest(portable_members(session.members)) != origin.get("members_digest", messages_digest([]))
                if members_changed and messages_digest(source.get("members", [])) != origin.get("members_digest", messages_digest([])):
                    raise ValueError("desktop and CLI both changed members; resolve conflict")
                if not members_changed:
                    session.members = merge_member_locations(source.get("members", []), session.members)
                    origin["members_digest"] = messages_digest(source.get("members", []))
                if len(session.messages) != count and messages_digest(remote) != origin["prefix_digest"]:
                    raise ValueError("desktop and CLI both changed; preserve both histories and resolve conflict")
                if len(session.messages) == count:
                    session.messages, session.context = remote, None
                    count = len(remote)
                    origin.update(synced_count=count, prefix_digest=messages_digest(remote))
                origin.update(source_digest=revision, model=source.get("model"), transport="live")
                session.save()
            if count == len(session.messages) and messages_digest(portable_members(session.members)) == origin.get("members_digest", messages_digest([])):
                return {"id": origin["id"], "appended": 0}
        else:
            count, revision = 0, None
        # Validate the whole CLI history, then send a complete incremental tool batch.
        converted = desktop_messages(session.messages)
        request = {"id": origin["id"] if origin else session.id, "revision": revision,
                   "token": uuid4().hex, "workspace": str(session.workspace),
                   "messages": converted[count:]}
        request["members"] = portable_members(session.members)
        if session.subagent and session.subagent.get("agent") == "member":
            request["parentId"] = session.subagent.get("desktop_parent")
        if session.persona:
            request.update(personaId=session.persona["id"], model=session.persona.get("model"))
        if session.desktop_model:
            request["model"] = session.desktop_model
        pending = {"transport": "live", "home": str(desktop.home), "request": request,
                   "prefix_digest": messages_digest(session.messages), "count": len(session.messages)}
        session.export_pending = pending
        session.save()
        result = desktop.call("write", **request)
        return finish_live(session, desktop, result, pending)


def finish_live(session, desktop, result, pending):
    # The server can return newer history when retrying an acknowledged-but-lost write response.
    session.messages = convert_messages(result["data"]["messages"], desktop)
    session.context = None
    session.members = merge_member_locations(result["data"].get("members", []), session.members)
    session.desktop_origin = {"home": str(desktop.home), "id": result["data"]["id"], "transport": "live",
        "model": result["data"].get("model"), "source_digest": result["revision"],
        "synced_count": len(session.messages), "prefix_digest": messages_digest(session.messages),
        "members_digest": messages_digest(result["data"].get("members", []))}
    session.export_pending = None
    session.save()
    return {"id": session.desktop_origin["id"], "appended": len(pending["request"]["messages"])}
