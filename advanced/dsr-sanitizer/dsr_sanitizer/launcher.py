"""How the user (or agent) runs the tool, for command hints in messages and JSON.

The full install is run as `python3 -m dsr_sanitizer …` (never through the `dsr`
console-script launcher: some machines block executing files in home folders). The
light edition (built by engine/tools/build_light.py) is a package folder next to a
`dsr.py` file, so there the hint is `python3 <skill dir>/dsr.py …`, the form its
SKILL.md uses. Both start the program through the interpreter.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

LIGHT = "python3 <skill dir>/dsr.py"
FULL = "python3 -m dsr_sanitizer"


@lru_cache(maxsize=1)
def command() -> str:
    """`python3 -m dsr_sanitizer`, or `python3 <skill dir>/dsr.py` in the light edition."""
    return LIGHT if (Path(__file__).resolve().parent.parent / "dsr.py").is_file() else FULL


def cmd(rest: str) -> str:
    """A full command line hint: cmd("prompt <output>") → "python3 -m dsr_sanitizer prompt <output>"."""
    return f"{command()} {rest}"
