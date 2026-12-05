#!/usr/bin/env python3
"""Entrypoint for the provider-neutral RootedOps mac-ai-handoff CLI."""

import sys
import hashlib
import json
from pathlib import Path


def verify_installed_bytes():
    root = Path(__file__).resolve().parent.parent
    manifest = root / "manifest.json"
    if manifest.exists():
        data = json.loads(manifest.read_text())
        for name, digest in data["files"].items():
            if Path(name).is_absolute() or ".." in Path(name).parts:
                raise SystemExit("Invalid installation manifest")
            path = root / name
            if path.is_symlink() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                raise SystemExit("Installation integrity failed; reinstall exact revision")


verify_installed_bytes()

from mac_ai.cli import main


if __name__ == "__main__":
    sys.exit(main())
