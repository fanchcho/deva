"""Desktop member references and independent member histories share their original IDs."""
from pathlib import Path

from deva_cli.infrastructure.persistence.session import Session


def portable_members(members):
    return [{k: v for k, v in member.items() if k not in ("cliSessionId", "cliQueue")} for member in members]


def share_members(desktop, parent, offline):
    from deva_cli.infrastructure.desktop.desktop_exchange import exchange_session
    for member in parent.members:
        ident = member.get("cliSessionId")
        if not ident:
            continue
        if parent.jobs.get(ident, {}).get("status") in ("queued", "running", "cancelling"):
            raise ValueError("wait for active members before sharing conversation")
        root = Path(member.get("root") or parent.workspace)
        child = Session(root, ident)
        child.subagent["desktop_parent"] = (parent.desktop_origin or {}).get("id", parent.id)
        child.save()
        exchange_session(desktop, child, offline)
        member["sessionId"] = child.desktop_origin["id"]


def merge_member_locations(remote, local):
    known = {member["sessionId"]: member for member in local}
    return [{**member, **{key: known.get(member["sessionId"], {})[key]
                         for key in ("cliSessionId", "cliQueue") if key in known.get(member["sessionId"], {})}}
            for member in remote]
