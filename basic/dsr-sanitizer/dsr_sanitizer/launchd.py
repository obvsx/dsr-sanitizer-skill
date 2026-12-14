"""Optional macOS extra: run `python3 -m dsr_sanitizer watch` for a project at login (launchd).

Nothing here is used by the engine. Paths come from the project and the
running Python; nothing is hard-coded.
"""

from __future__ import annotations

import plistlib
import re
import subprocess
import sys
from pathlib import Path

from .project import Project

LABEL_PREFIX = "com.dsr-sanitizer.watch."


def label(project: Project) -> str:
    return LABEL_PREFIX + re.sub(r"[^A-Za-z0-9.-]+", "-", project.root.name).strip("-").lower()


def plist_bytes(project: Project, python: str | None = None) -> bytes:
    root = str(project.root)
    return plistlib.dumps({
        "Label": label(project),
        "ProgramArguments": [python or sys.executable, "-m", "dsr_sanitizer", "watch",
                             "--project", root],
        "WorkingDirectory": root,
        "RunAtLoad": True,
        "KeepAlive": True,
        "StandardOutPath": str(project.logs / "watcher.out"),
        "StandardErrorPath": str(project.logs / "watcher.err"),
    })


def agent_path(project: Project, agents_dir: Path | None = None) -> Path:
    base = agents_dir or Path.home() / "Library" / "LaunchAgents"
    return base / f"{label(project)}.plist"


def install(project: Project, agents_dir: Path | None = None, run=subprocess.run,
            python: str | None = None) -> Path:
    path = agent_path(project, agents_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    project.logs.mkdir(parents=True, exist_ok=True)
    path.write_bytes(plist_bytes(project, python))
    run(["launchctl", "load", str(path)], check=False)
    return path


def uninstall(project: Project, agents_dir: Path | None = None, run=subprocess.run) -> Path | None:
    path = agent_path(project, agents_dir)
    if not path.exists():
        return None
    run(["launchctl", "unload", str(path)], check=False)
    path.unlink()
    return path
