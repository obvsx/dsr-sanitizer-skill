"""Project folder: `.dsr/` (dictionary, vault, settings, logs) plus output/, keys/ and the drop folders."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field, fields
from pathlib import Path

from .find.dictionary import CATEGORIES, Dictionary, create_dictionary, load_dictionary
from .launcher import cmd

DSR = ".dsr"
V1_RULES = Path("rules") / "rules_sanitation.xlsx"
SETTINGS_HEADER = "# DSR-sanitizer project settings\n"


class ProjectError(Exception):
    pass


@dataclass
class Settings:
    mode: str = "codes"
    categories: list = field(default_factory=lambda: list(CATEGORIES))
    language: str = "ru"
    llm_variants: str = "off"
    llm_endpoint: str = "http://127.0.0.1:11434/v1/chat/completions"
    llm_model: str = "qwen2.5:7b"
    llm_variants_consent: str = ""
    review_timeout: int = 900  # unused: the review page is parked in _later/; kept so old settings.toml files load


# Still read from old settings.toml files, no longer written.
UNUSED_SETTINGS = {"review_timeout"}

CONSENT_COMMAND = cmd("consent llm-variants --yes")


def has_consent(settings: Settings) -> bool:
    """The user agreed that the agent's model may see real names (per project)."""
    return settings.llm_variants == "agent" and bool(settings.llm_variants_consent)


def consent_status(settings: Settings) -> dict:
    """`{"agent_may_see_names": bool, "since": date or None}`."""
    ok = has_consent(settings)
    return {"agent_may_see_names": ok, "since": str(settings.llm_variants_consent) if ok else None}


def _parse_toml(text: str) -> dict:
    try:
        import tomllib
        return tomllib.loads(text)
    except ImportError:
        pass
    out: dict = {}
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip() if not re.search(r'"[^"]*#', line) else line.strip()
        if not line or line.startswith("[") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip()
        if value.startswith("[") and value.endswith("]"):
            out[key] = [v.strip().strip('"').strip("'") for v in value[1:-1].split(",") if v.strip()]
        elif value.startswith(('"', "'")):
            out[key] = value[1:-1]
        elif value in ("true", "false"):
            out[key] = value == "true"
        else:
            try:
                out[key] = int(value)
            except ValueError:
                out[key] = value
    return out


def _toml_value(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, list):
        return "[" + ", ".join('"' + str(x).replace('"', '\\"') + '"' for x in v) + "]"
    return '"' + str(v).replace("\\", "\\\\").replace('"', '\\"') + '"'


@dataclass
class Project:
    root: Path
    # File mode: the file is not inside a project. The dictionary, vault and logs live in the
    # user's DSR home; the user's folder gets only the sanitized file and its key, next to
    # the original (no output/, keys/ or input folders).
    file_mode: bool = False

    @property
    def dsr(self) -> Path:
        return self.root / DSR

    @property
    def dictionary_path(self) -> Path:
        for name in ("dictionary.xlsx", "dictionary.csv"):
            if (self.dsr / name).exists():
                return self.dsr / name
        return self.dsr / "dictionary.xlsx"

    @property
    def vault_path(self) -> Path:
        return self.dsr / "vault.json"

    @property
    def lock_path(self) -> Path:
        return self.dsr / "vault.lock"

    @property
    def settings_path(self) -> Path:
        return self.dsr / "settings.toml"

    @property
    def output(self) -> Path:
        return self.root / "output"

    @property
    def keys(self) -> Path:
        return self.root / "keys"

    @property
    def logs(self) -> Path:
        return self.dsr / "logs"

    @property
    def input_sanitize(self) -> Path:
        return self.root / "input-sanitize"

    @property
    def input_restore(self) -> Path:
        legacy = self.root / "input-desanitize"
        new = self.root / "input-restore"
        if legacy.exists() and not new.exists():
            return legacy
        return new

    def dictionary(self) -> Dictionary:
        if not self.dictionary_path.exists():
            return Dictionary()
        return load_dictionary(self.dictionary_path)

    def settings(self) -> Settings:
        s = Settings()
        if self.settings_path.exists():
            data = _parse_toml(self.settings_path.read_text(encoding="utf-8"))
            for f in fields(Settings):
                if f.name in data:
                    setattr(s, f.name, data[f.name])
        if isinstance(s.categories, str):
            s.categories = [c.strip().upper() for c in s.categories.split(",") if c.strip()]
        return s

    def save_settings(self, s: Settings) -> None:
        lines = [SETTINGS_HEADER]
        for f in fields(Settings):
            if f.name in UNUSED_SETTINGS:
                continue
            lines.append(f"{f.name} = {_toml_value(getattr(s, f.name))}\n")
        self.dsr.mkdir(parents=True, exist_ok=True)
        self.settings_path.write_text("".join(lines), encoding="utf-8")

    def ensure_folders(self) -> None:
        for d in ((self.logs,) if self.file_mode else (self.output, self.keys, self.logs)):
            d.mkdir(parents=True, exist_ok=True)

    def ensure_watch_folders(self) -> None:
        self.ensure_folders()
        for d in (self.input_sanitize, self.input_restore):
            for sub in ("processed", "failed"):
                (d / sub).mkdir(parents=True, exist_ok=True)

    def rel(self, path) -> str:
        path = Path(path)
        if self.file_mode:  # outputs sit next to the user's file: show where
            try:
                return str(path.resolve().relative_to(Path.cwd().resolve()))
            except ValueError:
                return str(path.resolve())
        try:
            return str(path.resolve().relative_to(self.root.resolve()))
        except ValueError:
            return path.name


def find_project(start: Path | None, explicit: Path | None = None) -> Project:
    """The project given explicitly, from DSR_PROJECT, or found by walking up from `start`."""
    if explicit:
        root = Path(explicit).expanduser().resolve()
        if not (root / DSR).is_dir():
            raise ProjectError(f"{root} is not a DSR-sanitizer project (no .dsr/). "
                               f"Create one with: {cmd('init')} {root}")
        return Project(root)
    if start is not None:
        p = Path(start).expanduser().resolve()
        cur = p if p.is_dir() else p.parent
        for d in [cur] + list(cur.parents):
            if (d / DSR).is_dir():
                return Project(d)
    env = os.environ.get("DSR_PROJECT")
    if env:
        return find_project(None, Path(env))
    return home_project()


def home_root() -> Path:
    """The user's DSR home (`DSR_HOME`, default `~/.dsr-sanitizer`): the dictionary, vault,
    consent and logs for files that are not inside a project."""
    env = os.environ.get("DSR_HOME")
    return Path(env).expanduser().resolve() if env else Path.home() / ".dsr-sanitizer"


def home_project() -> Project:
    """File mode: the DSR home as the project (created on first use, no folders but `.dsr/`)."""
    root = home_root()
    project = Project(root, file_mode=True)
    if not project.dsr.is_dir():
        project.dsr.mkdir(parents=True, exist_ok=True)
        create_dictionary(project.dsr / "dictionary.xlsx", [
            {"term": "Ромашка", "category": "ORG", "aliases": "Romashka", "generic": "банк"}])
        project.save_settings(Settings())
    return project


def _git_root(path: Path) -> Path | None:
    for d in [path] + list(path.parents):
        if (d / ".git").exists():
            return d
    return None


# Everything that holds real names: the key, the dictionary (every secret term),
# logs (originals), the drop folders (original files) and restored outputs.
GITIGNORE = (".dsr/vault.json", ".dsr/vault.lock", "keys/", ".dsr/dictionary.*",
             ".dsr/decisions.json", ".dsr/logs/", "logs/", "input-sanitize/", "input-restore/",
             "input-desanitize/", "output/*(restored)*")


def init_project(root: Path, import_v1: bool = False) -> tuple[Project, list[str]]:
    """Create the project layout. Returns the project and notices."""
    root = Path(root).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    project = Project(root)
    notices: list[str] = []
    project.dsr.mkdir(exist_ok=True)
    if not project.dictionary_path.exists():
        v1 = root / V1_RULES
        if import_v1 and v1.exists():
            d = load_dictionary(v1)
            rows = [{"term": e.term, "category": e.category, "generic": e.generic or ""}
                    for e in d.entries]
            create_dictionary(project.dsr / "dictionary.xlsx", rows)
            notices.append(f"Imported {len(rows)} terms from {V1_RULES} as the dictionary.")
        else:
            create_dictionary(project.dsr / "dictionary.xlsx", [
                {"term": "Ромашка", "category": "ORG", "aliases": "Romashka", "generic": "банк"}])
            if v1.exists():
                notices.append(f"Found v1 rules ({V1_RULES}). Import them with: "
                               f"{cmd('init')} {root} --import-v1")
    if not project.settings_path.exists():
        project.save_settings(Settings())
    project.ensure_watch_folders()
    git = _git_root(root)
    if git is not None:
        gi = root / ".gitignore"
        existing = gi.read_text(encoding="utf-8") if gi.exists() else ""
        lines = [ln for ln in GITIGNORE if ln not in existing.splitlines()]
        if lines:
            with gi.open("a", encoding="utf-8") as f:
                if existing and not existing.endswith("\n"):
                    f.write("\n")
                f.write("# DSR-sanitizer: keys, the dictionary, originals and logs never go into git\n"
                        + "\n".join(lines) + "\n")
    return project, notices
