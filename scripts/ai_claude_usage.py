#!/usr/bin/env python3
"""Collect Claude Code 5-hour and weekly usage from the native ``/usage`` screen, with no inference.

Claude Code has no supported JSON command for subscription usage (``claude auth status`` reports identity and
plan only), and its own ``api/oauth/usage`` call needs the login token, which this tool never reads. The native
``/usage`` dialog shows the percentages and reset times, so this collector drives the real CLI in a bounded
pseudo-terminal as the worker account and parses that screen:

* the only bytes ever sent are ``/usage``, Enter, Escape and ``/exit``+Enter: no prompt is submitted, so the model
  is never called and no allowance is consumed (slash commands run locally);
* it refuses to run if a metered-route credential (``ANTHROPIC_API_KEY`` and friends) is in the environment, so
  the CLI cannot be steered onto an API route, and it passes no credential of its own;
* output contains percentages, reset times and plan labels, never the account email or any token;
* every wait is bounded and the child is always terminated, even on failure.

Run as the worker account itself (``sudo -u ai-X python3 ai_claude_usage.py collect``) so the native login of that
account is the one observed; nothing is transferred between accounts.
"""

import argparse
import datetime as dt
import fcntl
import json
import os
from pathlib import Path
import pty
import re
import select
import signal
import struct
import sys
import termios
import time

KIND = "rootedops.claude_usage_observation"
SOURCE = "native_usage_screen"
SENT_KEYS = (b"/usage", b"\r", b"\x1b", b"/exit\r")  # the complete set of bytes this tool may write
METERED_ENV = frozenset({
    "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "ANTHROPIC_CUSTOM_HEADERS",
    "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_SKIP_BEDROCK_AUTH", "CLAUDE_CODE_USE_VERTEX",
    "CLAUDE_CODE_USE_FOUNDRY", "CLAUDE_CODE_USE_GATEWAY", "CLAUDE_CONFIG_DIR",
    "ANTHROPIC_BEDROCK_BASE_URL", "ANTHROPIC_VERTEX_BASE_URL", "ANTHROPIC_FOUNDRY_API_KEY",
    "AWS_BEARER_TOKEN_BEDROCK",
})
WINDOW_LABELS = {"session": "five_hour", "week (all models)": "weekly_all_models",
                 "week (sonnet only)": "weekly_sonnet", "week (opus only)": "weekly_opus"}
MONTHS = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov",
                                      "dec"), 1)}
ANSI = re.compile(r"\x1b\[[0-9;?<>=]*[A-Za-z]|\x1b[()][A-Z0-9]|\x1b\][^\x07]*\x07|\x1b[=>]")


class UsageError(Exception):
    def __init__(self, code, detail, **facts):
        super().__init__(detail)
        self.code, self.detail, self.facts = code, detail, facts


def screen_lines(raw):
    text = ANSI.sub("", raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw)
    out = []
    for line in text.replace("\r", "\n").split("\n"):
        line = re.sub(r"[ \t\u00a0]+", " ", line).strip()
        if line:
            out.append(line)
    return out


def _resolve_reset(text, now):
    """``6pm (UTC)`` / ``Dec 21, 8pm (UTC)`` / ``6:30am (America/New_York)`` -> aware datetime, else None."""
    m = re.fullmatch(r"(?:([A-Za-z]{3})[a-z]* (\d{1,2}), )?(\d{1,2})(?::(\d{2}))?\s*([ap]m) \(([A-Za-z0-9_/+-]+)\)",
                     text.strip())
    if not m:
        return None
    mon, day, hour, minute, ampm, zone = m.groups()
    try:
        tz = dt.timezone.utc if zone.upper() == "UTC" else __import__("zoneinfo").ZoneInfo(zone)
    except Exception:  # unknown zone name
        return None
    hour = int(hour) % 12 + (12 if ampm == "pm" else 0)
    local_now = now.astimezone(tz)
    try:
        if mon:
            month = MONTHS.get(mon.lower())
            if month is None:
                return None
            for year in (local_now.year, local_now.year + 1):
                cand = dt.datetime(year, month, int(day), hour, int(minute or 0), tzinfo=tz)
                if cand >= local_now - dt.timedelta(minutes=1):
                    return cand.astimezone(dt.timezone.utc)
            return None
        cand = local_now.replace(hour=hour, minute=int(minute or 0), second=0, microsecond=0)
        if cand < local_now - dt.timedelta(minutes=1):
            cand += dt.timedelta(days=1)
        return cand.astimezone(dt.timezone.utc)
    except ValueError:
        return None


def parse_usage_screen(raw, *, now=None):
    """Parse the plan-usage tab. Returns ``{"windows": {...}, "plan_label": ..., "extra_usage": ...}``.

    The terminal log holds every redraw, so the *last* block for each window wins. A window that is absent stays
    absent; a percentage outside 0-100 is dropped; nothing is estimated.
    """
    now = now or dt.datetime.now(dt.timezone.utc)
    lines = screen_lines(raw)
    windows, plan, extra = {}, None, "unknown"
    for i, line in enumerate(lines):
        header = re.fullmatch(r"Current (session|week \([^)]*\))", line, re.I)
        if header:
            key = WINDOW_LABELS.get(header.group(1).lower())
            if key is None:
                key = "other_" + re.sub(r"[^a-z0-9]+", "_", header.group(1).lower()).strip("_")
            used = reset_text = progress = None
            for follow in lines[i + 1:i + 5]:
                if re.match(r"Current (session|week)", follow, re.I):
                    break
                pct = re.search(r"(\d{1,3}(?:\.\d+)?)\s*%\s*used", follow)
                if pct and used is None:
                    used = float(pct.group(1))
                rst = re.match(r"Resets (.+?)(?: · (.+))?$", follow)
                if rst and reset_text is None:
                    reset_text, progress = rst.group(1).strip(), rst.group(2)
            if used is not None and 0 <= used <= 100:
                resolved = _resolve_reset(reset_text or "", now)
                windows[key] = {"used_percent": used, "resets_at_text": reset_text,
                                "resets_at": resolved.replace(microsecond=0).isoformat() if resolved else None,
                                "progress_text": progress}
        banner = re.search(r"· Claude (Team|Max|Pro|Enterprise)\b", line)
        if banner:
            plan = banner.group(1).lower()
        if re.search(r"Run /usage-credits to turn on usage credits", line):
            extra = "not_enabled"
    return {"windows": windows, "plan_label": plan, "extra_usage": extra}


def check_environment(env):
    present = sorted(n for n in METERED_ENV if (env or {}).get(n, "").strip())
    if present:
        raise UsageError("metered_credentials_present", "refusing to start Claude Code with API-route credentials "
                         "in the environment; the observation could be about the wrong billing route", names=present)


def collect(*, claude=None, cwd=None, env=None, timeout=60, ready_timeout=25, usage_timeout=20.0,
            clock=time.monotonic):
    """Drive ``/usage`` in a pseudo-terminal and return the parsed observation (see module docstring)."""
    env = dict(os.environ if env is None else env)
    check_environment(env)
    claude = claude or os.path.expanduser("~/.local/bin/claude")
    if not os.access(claude, os.X_OK):
        raise UsageError("claude_not_found", "the Claude Code executable was not found for this account")
    env.update(TERM="xterm-256color")
    for name in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT"):
        env.pop(name, None)  # not a nested session of the one that launched us
    deadline = clock() + timeout
    pid, fd = pty.fork()
    if pid == 0:  # child: become the CLI
        try:
            os.chdir(cwd or os.getcwd())
            os.execvpe(claude, [claude], env)
        finally:
            os._exit(127)
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", 50, 140, 0, 0))
    buf, sent = bytearray(), []

    def pump(seconds, until=None):
        end = min(clock() + seconds, deadline)
        while clock() < end:
            readable, _, _ = select.select([fd], [], [], 0.25)
            if readable:
                try:
                    chunk = os.read(fd, 65536)
                except OSError:
                    return False
                if not chunk:
                    return False
                buf.extend(chunk)
            if until and until(bytes(buf)):
                return True
        return False

    def send(data):
        assert data in SENT_KEYS, "only fixed, prompt-free keystrokes may be sent"
        sent.append(data)
        os.write(fd, data)

    try:
        if not pump(ready_timeout, lambda b: "❯".encode() in b or b"Not logged in" in b or b"/login" in b):
            raise UsageError("not_ready", "the Claude Code input prompt did not appear in time")
        if b"Not logged in" in bytes(buf) or b"Please run /login" in bytes(buf):
            raise UsageError("unauthenticated", "this account is not logged in to Claude Code")
        pump(2.0)  # let the welcome screen settle before typing
        send(b"/usage")
        pump(1.0)
        send(b"\r")
        done = lambda b: (b"Current week" in b and b"used" in b  # noqa: E731
                          and len(re.findall(rb"Refreshing usage", b)) <= len(re.findall(rb"Current week", b)) + 1)
        pump(usage_timeout, until=lambda b: done(b) and b"Resets" in b)
        pump(1.5)  # take the final redraw
        observed_at = dt.datetime.now(dt.timezone.utc)
        parsed = parse_usage_screen(bytes(buf), now=observed_at)
        send(b"\x1b")
        pump(0.8)
        send(b"/exit\r")
        pump(2.0)
        if "five_hour" not in parsed["windows"] and "weekly_all_models" not in parsed["windows"]:
            raise UsageError("usage_screen_not_found", "the /usage screen did not show plan usage windows")
    finally:
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.kill(pid, sig)
            except ProcessLookupError:
                break
            time.sleep(0.3)
        try:
            os.waitpid(pid, os.WNOHANG)
        except ChildProcessError:
            pass
        try:
            os.close(fd)
        except OSError:
            pass
    return observation(parsed, observed_at, sent)


def observation(parsed, observed_at, sent=()):
    return {"kind": KIND, "schema_version": 1, "source": SOURCE,
            "observed_at": observed_at.replace(microsecond=0).isoformat(),
            "linux_account": os.environ.get("USER") or str(os.getuid()), "plan": parsed["plan_label"],
            "windows": parsed["windows"], "billing_basis": "subscription",
            "extra_usage_credits": parsed["extra_usage"],
            "api_equivalent_cost_usd": None,
            "inference_requests": 0, "keystrokes_sent": [k.decode() for k in sent]}


def quota_groups(obs):
    """Inventory-shaped quota group, using the same field names as ai_worker_inventory."""
    windows = []
    for name, minutes in (("five_hour", 300), ("weekly_all_models", 10080)):
        w = obs["windows"].get(name)
        used = w["used_percent"] if w else None
        windows.append({"window": name, "duration_minutes": minutes,
                        "remaining_fraction": round(1 - used / 100, 4) if used is not None else None,
                        "reset_at": w["resets_at"] if w else None})
    values = [w["remaining_fraction"] for w in windows]
    state = ("exhausted" if any(v == 0 for v in values) else "unknown" if any(v is None for v in values)
             else "available")
    return state, [{"id": "claude_subscription", "state": state, "windows": windows}]


def merge_into_inventory(snapshot, obs, *, account):
    """Return a copy of an inventory snapshot whose claude row for ``account`` carries the observed allowance."""
    out = json.loads(json.dumps(snapshot))
    row = next((r for r in out.get("resources", []) if r.get("linux_account") == account
                and r.get("provider") == "claude"), None)
    if row is None:
        raise UsageError("inventory_row_missing", "no claude row for this account in the inventory", account=account)
    if row.get("authenticated") is not True:
        raise UsageError("not_authenticated", "usage is merged only into an authenticated row")
    state, groups = quota_groups(obs)
    row.update(quota_state=state, quota_groups=groups, observed_at=obs["observed_at"], quota_source=SOURCE)
    row.pop("quota_reason", None)
    row["status"] = "ok" if state != "unknown" else "quota_unknown"
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("collect", help="run /usage in a bounded pseudo-terminal (no inference)")
    c.add_argument("--claude")
    c.add_argument("--cwd")
    c.add_argument("--timeout", type=int, default=60)
    m = sub.add_parser("merge", help="merge an observation into a worker inventory snapshot")
    m.add_argument("--inventory", required=True)
    m.add_argument("--observation", required=True)
    m.add_argument("--account", required=True)
    args = ap.parse_args(argv)
    try:
        if args.cmd == "collect":
            print(json.dumps(collect(claude=args.claude, cwd=args.cwd, timeout=args.timeout), indent=2,
                             sort_keys=True))
        else:
            inv = json.loads(Path(args.inventory).read_text())
            obs = json.loads(Path(args.observation).read_text())
            print(json.dumps(merge_into_inventory(inv, obs, account=args.account), indent=2, sort_keys=True))
    except UsageError as exc:
        print(json.dumps({"ok": False, "error": exc.code, "detail": exc.detail, **exc.facts}, indent=2))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
