"""Desktop persona reading and immutable per-session identity binding."""
import re

from deva_cli.infrastructure.desktop.extensions import frontmatter, scalar


def load_persona(desktop, ident):
    if not isinstance(ident, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", ident):
        raise ValueError("invalid persona ID")
    file = (desktop.home / "personas" / (ident + ".md")).resolve(strict=True)
    if not file.is_relative_to(desktop.home):
        raise ValueError("persona path escapes DEVA_HOME")
    data, body = frontmatter(file.read_text(encoding="utf-8"))
    return {"id": ident, "name": scalar(data, "name") or ident,
            "description": scalar(data, "description"), "model": scalar(data, "model"),
            "workspace": scalar(data, "workspace"), "prompt": body.strip()}


def list_personas(desktop):
    directory = (desktop.home / "personas").resolve()
    if not directory.is_relative_to(desktop.home):
        raise ValueError("personas directory escapes DEVA_HOME")
    return [load_persona(desktop, file.stem) for file in sorted(directory.glob("*.md"))]


def bind_persona(session, desktop, requested=None):
    """Never silently change the identity or data root of an existing conversation."""
    if session.desktop_origin and (not desktop or str(desktop.home) != session.desktop_origin["home"]):
        raise ValueError("imported session requires the original --deva-home")
    if session.persona:
        if not desktop or str(desktop.home) != session.persona["home"]:
            raise ValueError("resuming this persona requires the original --deva-home")
        if requested and requested != session.persona["id"]:
            raise ValueError("cannot change persona of an existing session; start a new session")
        return load_persona(desktop, session.persona["id"])
    if not desktop:
        if requested:
            raise ValueError("--persona requires --deva-home")
        return None
    ident = requested
    if not ident and (desktop.home / "personas/general.md").exists():
        ident = "general"
    if not ident:
        return None
    record = load_persona(desktop, ident)
    session.persona = {"id": ident, "home": str(desktop.home), "model": record["model"]}
    return record


def selected_desktop_model(desktop, explicit, session):
    if explicit:
        return desktop.model(explicit)
    preferred = (session.desktop_origin or {}).get("model") or session.desktop_model or (session.persona or {}).get("model")
    if preferred:
        try:
            return desktop.model(preferred)
        except ValueError as exc:
            # Match desktop fallback only for a removed model, never an unsupported adapter.
            if not str(exc).startswith("desktop model reference not found:"):
                raise
    return desktop.model()
