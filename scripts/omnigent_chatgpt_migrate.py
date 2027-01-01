#!/usr/bin/env python3
"""Entry point for the RootedOps ChatGPT -> Omnigent migration CLI."""

from __future__ import annotations

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from integrations.omnigent_migration.cli import main  # noqa: E402


if __name__ == "__main__":
    raise SystemExit(main())
