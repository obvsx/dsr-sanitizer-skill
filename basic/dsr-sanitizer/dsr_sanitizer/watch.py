"""`python3 -m dsr_sanitizer watch`: drop a file into input-sanitize/ or input-restore/ and it is processed.

Ported from v1 `scripts/watch.py`: polling, a file is handled once its
(size, mtime) is unchanged between two polls, lock files and dotfiles are
skipped, originals move to processed/ or failed/ without overwriting, and
`--process-existing` handles files already present. It uses the project's
default mode and categories, replaces the dictionary terms only (never an
automatically found item: nobody approved it), never prompts, and waits (never fails) while
another run holds the vault lock.
"""

from __future__ import annotations

import shutil
import signal
from collections import Counter
import time
import traceback
from datetime import datetime
from pathlib import Path

from . import formats
from .engine import unique_path
from .project import Project

WATCHER_LOG = "watcher.log"
PROCESSED, FAILED = "processed", "failed"


def is_candidate(path: Path) -> bool:
    """A real document: not a lock file (`~$name.xlsx`), a dotfile or a folder."""
    return (path.is_file() and path.suffix.lower() in formats.SUPPORTED
            and not path.name.startswith("~$") and not path.name.startswith("."))


def snapshot(folder: Path) -> dict:
    out = {}
    if not folder.exists():
        return out
    for path in folder.iterdir():
        if is_candidate(path):
            try:
                st = path.stat()
            except OSError:
                continue
            out[path] = (st.st_size, st.st_mtime)
    return out


def move_aside(path: Path, sub: str) -> Path:
    dest_dir = path.parent / sub
    dest_dir.mkdir(exist_ok=True)
    dest = unique_path(dest_dir / path.name)
    shutil.move(str(path), str(dest))
    return dest


class Watcher:
    def __init__(self, project: Project, process_existing: bool = False, echo: bool = True):
        self.project = project
        self.echo = echo
        project.ensure_watch_folders()
        self.folders = {"sanitize": project.input_sanitize, "restore": project.input_restore}
        self.known = {mode: ({} if process_existing else snapshot(folder))
                      for mode, folder in self.folders.items()}
        self.pending: dict[Path, tuple] = {}
        if project.input_restore.name == "input-desanitize":
            self.log("note: using the v1 folder input-desanitize/ for restores "
                     "(rename it to input-restore/)")

    def log(self, message: str) -> None:
        stamped = f"{datetime.now():%Y-%m-%d %H:%M:%S}  {message}"
        if self.echo:
            print(stamped, flush=True)
        self.project.logs.mkdir(parents=True, exist_ok=True)
        with (self.project.logs / WATCHER_LOG).open("a", encoding="utf-8") as f:
            f.write(stamped + "\n")

    def poll(self) -> None:
        for mode, folder in self.folders.items():
            current = snapshot(folder)
            for path, stamp in current.items():
                if self.known[mode].get(path) == stamp:
                    continue
                if self.pending.get(path) == stamp:
                    self.handle(path, mode)
                    self.pending.pop(path, None)
                    self.known[mode].pop(path, None)
                else:
                    self.pending[path] = stamp  # settle for one more poll
            for path in list(self.known[mode]):
                if path not in current:
                    self.known[mode].pop(path, None)
            for path in list(self.pending):
                if path.parent == folder and path not in current:
                    self.pending.pop(path, None)

    def handle(self, path: Path, mode: str) -> None:
        try:
            if mode == "sanitize":
                self._sanitize(path)
            else:
                self._restore(path)
        except Exception as exc:  # one bad file never stops the watcher
            moved = move_aside(path, FAILED)
            self.log(f"ERROR     {mode}  {path.name}: {exc}")
            self.log(f"          moved to {self.project.rel(moved)}")
            from .engine import DsrError
            if not isinstance(exc, (ValueError, FileNotFoundError, DsrError)):
                self.log("          " + traceback.format_exc().replace("\n", "\n          "))

    def _sanitize(self, path: Path) -> None:
        from .engine import sanitize_file
        settings = self.project.settings()
        cats = settings.categories or None
        r = sanitize_file(path, self.project, mode=settings.mode, categories=cats,
                          unique_output=True)
        output = r.output
        if r.leak_count:
            marked = unique_path(output.with_name(output.name.replace("(sntzd)", "(sntzd LEAKS)")))
            output.rename(marked)
            if r.key_file and r.key_file.exists():
                from .engine import key_path
                r.key_file.rename(key_path(r.key_file.parent, marked))
            output = marked
        move_aside(path, PROCESSED)
        n = r.total
        line = (f"{'sanitize':<10} {path.name} -> {self.project.rel(output)}  "
                f"({n} replacement{'' if n == 1 else 's'})  ")
        line += f"LEAKS: {r.leak_count}" if r.leak_count else "leaks: 0"
        line += f"  images: {r.media.images}"
        if r.media.embedded:
            line += f"  embedded: {r.media.embedded}"
        auto = sum(r.auto_not_replaced.values())
        if auto:
            line += f"  found automatically, not replaced: {auto}"
        self.log(line)
        if r.log:
            self.log(f"          log: {self.project.rel(r.log)}")

    def _restore(self, path: Path) -> None:
        from .engine import DsrError, restore_file
        from .vault import Vault
        if not self.project.vault_path.exists():
            raise DsrError("this project has no vault yet — unknown codes, wrong project or key?")
        key = Vault.load(self.project.vault_path)
        check = restore_file(path, key, project=self.project, check=True)
        if check.restored == 0 and any(f.reason == "unknown-code" for f in check.flags):
            raise DsrError("unknown codes only — wrong project or key?")
        # One mistyped code doesn't fail the file: the rest is restored, the code is flagged.
        r = restore_file(path, key, project=self.project, unique_output=True)
        move_aside(path, PROCESSED)
        line = f"{'restore':<10} {path.name} -> {self.project.rel(r.output)}  ({r.restored} codes)"
        if r.flags:
            reasons = Counter(f.reason for f in r.flags)
            line += "  flagged: " + ", ".join(f"{k} {v}" for k, v in sorted(reasons.items()))
        self.log(line)


def watch(project: Project, interval: float = 2.0, process_existing: bool = False,
          once: bool = False) -> None:
    if once:
        # One pass over what is there now: two polls back to back (the second one
        # sees the files settled), files already present included.
        w = Watcher(project, process_existing=True)
        w.poll()
        w.poll()
        return
    w = Watcher(project, process_existing=process_existing)

    def on_terminate(_signum, _frame):  # launchd stops the job with SIGTERM
        raise KeyboardInterrupt

    try:
        signal.signal(signal.SIGTERM, on_terminate)
    except ValueError:
        pass
    w.log(f"watcher started — polling {project.rel(w.folders['sanitize'])}, "
          f"{project.rel(w.folders['restore'])} every {interval:g}s")
    if process_existing:
        w.log("          --process-existing: handling files already present")
    try:
        while True:
            w.poll()
            time.sleep(interval)
    except KeyboardInterrupt:
        w.log("watcher stopped")
