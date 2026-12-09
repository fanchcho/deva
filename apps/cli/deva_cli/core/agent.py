"""Model -> tools -> results loop, independent of Electron and Node."""
import subprocess
from deva_cli.core.context import prepare_context



def run_turn(session, provider, tools, prompt, emit, max_steps=20, system_override=None):
    with session.turn_lock():
        return run_locked_turn(session, provider, tools, prompt, emit, max_steps, system_override)


def run_locked_turn(session, provider, tools, prompt, emit, max_steps, system_override=None):
    session.messages.append({"role": "user", "content": prompt})
    system = build_system(session)
    try:
        if tools.extensions:
            system["content"] += tools.extensions.context()
        if system_override is not None:
            system["content"] = system_override
        if tools.subagents:
            tools.subagents.system = system["content"]
            tools.subagents.emit = emit
        base_system = system["content"]
        for _ in range(max_steps):
            if getattr(tools, "cancelled", None) and tools.cancelled.is_set():
                raise RuntimeError("task cancelled")
            if getattr(tools, "member_tools", None):
                tools.member_tools.insert_pending()
            if tools.subagents:
                tools.subagents.deliver()
            if getattr(tools, "members", None):
                import json
                system["content"] = base_system + "\nProject members: " + json.dumps(tools.members.active(), ensure_ascii=False)
            session.save()
            specs = tools.specs()
            messages = prepare_context(session, provider, system, specs)
            delta = getattr(emit, "delta", None) if getattr(provider, "stream_output", False) else None
            message = (provider.complete(messages, specs, delta) if delta
                       else provider.complete(messages, specs))
            session.messages.append(message)
            session.save()
            if delta:
                emit.finish()
            elif message.get("content"):
                emit(message["content"])
            calls = message.get("tool_calls") or []
            if not calls:
                if getattr(tools, "member_tools", None) and tools.member_tools.insert_pending():
                    continue
                if tools.subagents and tools.subagents.deliver(wait=True):
                    continue
                return
            for call in calls:
                if getattr(tools, "cancelled", None) and tools.cancelled.is_set():
                    raise RuntimeError("task cancelled")
                try:
                    result = tools.execute(call["function"]["name"], call["function"]["arguments"], call["id"])
                except subprocess.TimeoutExpired:
                    result = "Tool execution timed out and was terminated; inspect any partial changes."
                session.messages.append({"role": "tool", "tool_call_id": call["id"], "content": result})
                session.save()
        raise RuntimeError(f"stopped after {max_steps} model steps; task may be incomplete")
    finally:
        session.repair_pending()
        session.save()


def build_system(session):
    system = {"role": "system", "content": (
        "You are Deva, a coding assistant. Use tools to inspect before editing. "
        "Work only in the workspace: " + str(session.workspace) + ". "
        "Honor workspace AGENTS.md instructions. Never claim actions without tool evidence. "
        "Read/write tools are workspace scoped; shell execution is not sandboxed. "
        "Respect denied tools and report incomplete work honestly.")}
    instructions = session.workspace / "AGENTS.md"
    if instructions.is_file() and instructions.resolve().is_relative_to(session.workspace):
        system["content"] += "\nWorkspace instructions:\n" + instructions.read_text(encoding="utf-8")
    return system
