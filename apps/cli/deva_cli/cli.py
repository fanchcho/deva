"""Terminal entry point. stdout is assistant text; diagnostics go to stderr."""
import argparse
import json
import os
from pathlib import Path
import sys

from .agent import run_turn
from .provider import Provider
from .session import Session
from .tools import Tools


def positive(value):
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("must be positive")
    return number


def parser():
    result = argparse.ArgumentParser(description="Deva standalone Python CLI")
    result.add_argument("prompt", nargs="?", help="one-shot prompt; omit for interactive chat")
    result.add_argument("--workspace", type=Path, default=Path.cwd())
    result.add_argument("--model", default=os.environ.get("DEVA_MODEL"))
    result.add_argument("--base-url", default=os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1"))
    result.add_argument("--resume", metavar="SESSION_ID")
    result.add_argument("--list-sessions", action="store_true")
    result.add_argument("--yes", action="store_true", help="authorize writes and unsandboxed shell commands")
    result.add_argument("--max-steps", type=positive, default=20)
    result.add_argument("--timeout", type=positive, default=120, help="model request timeout in seconds")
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


def main(argv=None):
    arguments = parser()
    args = arguments.parse_args(argv)
    try:
        if args.list_sessions:
            root = args.workspace.resolve(strict=True)
            directory = root / ".deva" / "cli" / "sessions"
            if not directory.resolve().is_relative_to(root):
                raise ValueError("session directory escapes workspace")
            for path in sorted(directory.glob("*.json")):
                print(path.stem)
            return 0
        if not args.model:
            arguments.error("set --model or DEVA_MODEL")
        session = Session(args.workspace, args.resume)
        provider = Provider(args.base_url, args.model, os.environ.get("OPENAI_API_KEY", ""), args.timeout)
        tools = Tools(session.workspace, lambda name, values: approval(name, values, args.yes), args.command_timeout)
        print(f"Session: {session.id}", file=sys.stderr)
        if args.prompt is not None or not sys.stdin.isatty():
            prompt = args.prompt if args.prompt is not None else sys.stdin.read()
            if not prompt.strip():
                raise ValueError("prompt is empty")
            run_turn(session, provider, tools, prompt, print, args.max_steps)
            return 0
        print("Deva — /exit to quit, /session to show session ID", file=sys.stderr)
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
            elif prompt:
                try:
                    run_turn(session, provider, tools, prompt, print, args.max_steps)
                except (RuntimeError, OSError, ValueError) as exc:
                    print(f"Error: {exc}", file=sys.stderr)
    except KeyboardInterrupt:
        print("\nInterrupted; session saved when available.", file=sys.stderr)
        return 130
    except (RuntimeError, OSError, ValueError, KeyError, TypeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0
