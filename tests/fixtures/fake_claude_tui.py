#!/usr/bin/env python3
"""Stand-in for the Claude Code TUI: prints a prompt, answers /usage, records every keystroke it receives."""
import os
import sys
import time

log = os.environ["FAKE_CLAUDE_KEYLOG"]
mode = os.environ.get("FAKE_CLAUDE_MODE", "ok")
fixture = os.environ.get("FAKE_CLAUDE_SCREEN", "")
if mode == "logged_out":
    sys.stdout.write("Not logged in · Please run /login\n")
    sys.stdout.flush()
    time.sleep(30)
sys.stdout.write("Claude Code v0 · Opus 5.5 · Claude Team\n❯ Try something\n")
sys.stdout.flush()
fd = sys.stdin.fileno()
import termios, tty
tty.setraw(fd)
buffer = b""
while True:
    chunk = os.read(fd, 1024)
    if not chunk:
        break
    with open(log, "ab") as fh:
        fh.write(chunk + b"|")
    buffer += chunk
    if b"/usage\r" in buffer:
        buffer = b""
        sys.stdout.write("Refreshing usage…\r\n")
        if mode != "no_windows":
            sys.stdout.write(open(fixture, "rb").read().decode("utf-8", "replace"))
        else:
            sys.stdout.write("Session\r\nEstimated cost:$0.0000\r\n")
        sys.stdout.flush()
    if b"/exit\r" in buffer:
        break
