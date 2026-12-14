#!/usr/bin/env python3
"""DSR-sanitizer, light edition: python3 dsr.py <command> ... (see SKILL.md)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from dsr_sanitizer.cli import main  # noqa: E402

sys.exit(main())
