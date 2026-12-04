#!/usr/bin/env python3
"""Entrypoint for the provider-neutral RootedOps mac-ai-handoff CLI."""

import sys

from mac_ai.cli import main


if __name__ == "__main__":
    sys.exit(main())
