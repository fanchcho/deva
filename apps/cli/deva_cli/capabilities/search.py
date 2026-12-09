"""Workspace search using ripgrep's bounded subprocess execution."""
from pathlib import Path
import subprocess


def search(workspace, name, args):
    root = (workspace / args.get("path", ".")).resolve(strict=True)
    if not root.is_relative_to(workspace):
        raise ValueError("search path is outside workspace")
    exclusions = ["-g", "!.git", "-g", "!node_modules", "-g", "!dist", "-g", "!.deva"]
    common = ["rg", "--hidden", "--color", "never", *exclusions]
    if name == "glob":
        command = [*common, "--files", "-g", args["pattern"], "--", str(root)]
    else:
        command = [*common, "--line-number", "--with-filename", "--max-filesize", "2M", "--max-count", "200"]
        if args.get("ignore_case"):
            command.append("--ignore-case")
        if args.get("glob"):
            command.extend(["-g", args["glob"]])
        command.extend(["-e", args["pattern"], "--", str(root)])
    try:
        run = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
    except FileNotFoundError:
        raise ValueError("glob/grep requires ripgrep (rg) on PATH") from None
    if run.returncode not in (0, 1):
        raise ValueError(run.stderr.decode("utf-8", errors="replace").strip())
    lines = run.stdout.decode("utf-8", errors="replace").splitlines()
    if name == "glob":
        paths = [Path(line) for line in lines]
        paths = [p for p in paths if p.resolve().is_relative_to(workspace)]
        paths.sort(key=lambda p: p.stat().st_mtime_ns, reverse=True)
        return "\n".join(str(p.relative_to(workspace)) for p in paths)
    return "\n".join(lines)
