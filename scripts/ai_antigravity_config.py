#!/usr/bin/env python3
"""Repository-managed Antigravity persistent sandboxed Auto mode config (#195, #216).

Addresses the root cause discovered during Omnigent v0.24.0 acceptance:

* ``omnigent/harnesses/antigravity_native/bridge.py`` (``seed_isolated_agy_home``)
  copies ``~/.gemini/antigravity-cli/settings.json`` into each session's
  ``<bridge_dir>/agy-home/.gemini/antigravity-cli/settings.json`` once at
  session creation (passing ``--gemini_dir`` while keeping ``HOME`` intact).
* Selecting option 3 ("Persist to settings.json") inside an Omnigent web
  session writes to that session's isolated ``agy-home``, NEVER back to
  ``~/.gemini/antigravity-cli/settings.json``. Every new session therefore
  starts from the stale global file and prompts again for routine commands.
* ``omnigent/harnesses/antigravity_native/launch.py`` does not pass
  ``--mode auto`` or ``--sandbox``; effective execution mode comes from
  ``agentMode`` and ``enableTerminalSandbox`` in the seeded ``settings.json``.

Safety boundaries:

* Preserves existing settings, rules and credentials (never reads or writes
  ``antigravity-oauth-token`` or other credential files).
* Never disables AppArmor globally, never writes ``agentMode: "turbo"``, never
  requests ``--dangerously-skip-permissions``, and rejects blanket
  ``command(*)`` or ``unsandboxed(*)`` allow rules.
* Configures ``Deny > Ask > Allow`` guardrails so routine reads, edits, builds
  and tests run smoothly in sandboxed ``auto`` mode while sensitive, privileged
  or destructive operations remain denied or require explicit approval.
* Explicitly reports when sandbox / ``auto`` mode prerequisites are unavailable
  instead of silently claiming ``auto`` mode is active.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import stat
import subprocess
import sys
import tempfile

# Minimum Linux agy CLI version with auto mode (official docs: v1.3.5+).
MIN_AUTO_MODE_VERSION = (1, 3, 5)
# Default managed allow/ask/deny baselines (Deny > Ask > Allow precedence).
DEFAULT_ALLOW_RULES = (
    "mcp(omnigent/*)",
    "command(pwd)",
    "command(ls)",
    "command(cat)",
    "command(head)",
    "command(tail)",
    "command(wc)",
    "command(grep)",
    "command(rg)",
    "command(find)",
    "command(stat)",
    "command(which)",
    "command(git status)",
    "command(git diff)",
    "command(git log)",
    "command(git branch)",
    "command(git show)",
    "command(git rev-parse)",
    "command(git ls-files)",
    "command(git ls-remote)",
    "command(git check-ignore)",
    "command(python3 -m unittest)",
    "command(make validate)",
    "command(make release-check)",
)
DEFAULT_ASK_RULES = (
    "command(git push)",
    "command(git commit)",
    "command(git checkout)",
    "command(git switch)",
    "command(git worktree add)",
    "command(git worktree remove)",
    "command(gh pr create)",
    "command(gh pr edit)",
    "command(gh pr merge)",
    "command(gh issue)",
    "command(npm install)",
    "command(pip install)",
    "command(uv pip install)",
    "command(docker compose)",
    "command(curl)",
    "command(ssh)",
    "command(scp)",
    "command(rsync)",
)
DEFAULT_DENY_RULES = (
    "command(sudo)",
    "command(su)",
    "command(rm -rf)",
    "command(git push --force)",
    "command(git push -f)",
    "command(git reset --hard)",
    "command(git clean -fd)",
    "command(chmod 777)",
    "command(chown -R)",
    "command(mkfs)",
    "command(dd)",
    "command(shutdown)",
    "command(reboot)",
    "command(systemctl)",
    "command(aa-disable)",
    "command(aa-complain)",
    "read_file(~/.ssh)",
    "write_file(~/.ssh)",
    "write_file(/etc)",
)
FORBIDDEN_ALLOW_RULES = frozenset({
    "command(*)",
    "unsandboxed(*)",
    "write_file(*)",
    "mcp(*)",
})
FORBIDDEN_MODES = frozenset({"turbo", "bypassPermissions", "skip"})
AUTO_MODE_VALUES = ("auto", "accept-edits", "plan")


class AntigravityConfigError(ValueError):
    """Fail-closed configuration or safety error."""

    def __init__(self, code: str, detail: str, **facts):
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail
        self.facts = facts

    def as_dict(self) -> dict:
        out = {"error": self.code, "detail": self.detail}
        if self.facts:
            out["facts"] = self.facts
        return out


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def settings_path_for(home: Path | None = None) -> Path:
    return (home or Path.home()) / ".gemini" / "antigravity-cli" / "settings.json"


def backup_dir_for(settings_path: Path) -> Path:
    return settings_path.parent / "backups"


def _parse_version(text: str | None) -> tuple[int, ...] | None:
    if not text:
        return None
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", text)
    return tuple(int(g) for g in m.groups()) if m else None


def probe_agy_cli(home: Path | None = None) -> dict:
    """Detect installed agy binary and version without touching credentials."""
    exe = shutil.which("agy")
    if not exe and home is not None:
        cand = home / ".local" / "bin" / "agy"
        if cand.is_file():
            exe = str(cand)
    if not exe:
        return {"installed": False, "path": None, "version": None, "auto_mode_version_ok": False}
    try:
        proc = subprocess.run(
            [exe, "--version"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=10,
        )
        raw = (proc.stdout or proc.stderr or "").strip()
        parsed = _parse_version(raw)
        return {
            "installed": True,
            "path": exe,
            "version": raw.splitlines()[0] if raw else None,
            "version_tuple": list(parsed) if parsed else None,
            "auto_mode_version_ok": bool(parsed and parsed >= MIN_AUTO_MODE_VERSION),
        }
    except (OSError, subprocess.SubprocessError):
        return {"installed": True, "path": exe, "version": None, "auto_mode_version_ok": False}


def probe_sandbox_environment(*, runner=subprocess.run) -> dict:
    """Read-only check of Linux user namespaces and AppArmor restriction state."""
    restrict_val = None
    sysctl_path = Path("/proc/sys/kernel/apparmor_restrict_unprivileged_userns")
    if sysctl_path.is_file():
        try:
            restrict_val = sysctl_path.read_text(encoding="utf-8").strip()
        except OSError:
            restrict_val = "unreadable"

    attr_current = None
    attr_path = Path("/proc/self/attr/current")
    if attr_path.is_file():
        try:
            attr_current = attr_path.read_text(encoding="utf-8").strip()
        except OSError:
            attr_current = "unreadable"

    apparmor_profiles = []
    apparmor_dir = Path("/etc/apparmor.d")
    if apparmor_dir.is_dir():
        try:
            for entry in sorted(apparmor_dir.iterdir()):
                if any(tok in entry.name.lower() for tok in ("agy", "antigravity", "bwrap", "userns")):
                    apparmor_profiles.append(entry.name)
        except OSError:
            pass

    userns_ok = False
    userns_detail = None
    try:
        res = runner(
            ["unshare", "-U", "true"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=5,
        )
        userns_ok = res.returncode == 0
        userns_detail = "allowed" if userns_ok else (res.stderr or res.stdout or "denied").strip()[:160]
    except (OSError, subprocess.SubprocessError) as exc:
        userns_detail = type(exc).__name__

    return {
        "apparmor_restrict_unprivileged_userns": restrict_val,
        "process_apparmor_label": attr_current,
        "relevant_apparmor_profiles": apparmor_profiles,
        "unprivileged_userns_usable": userns_ok,
        "unprivileged_userns_detail": userns_detail,
        "sandbox_available": userns_ok,
    }


def evaluate_auto_mode_availability(agy_info: dict, sandbox_info: dict) -> dict:
    """Explicitly report whether sandboxed auto mode is available and why not."""
    reasons = []
    if not agy_info.get("installed"):
        reasons.append("agy_cli_missing")
    elif not agy_info.get("auto_mode_version_ok"):
        reasons.append("agy_version_too_old_or_unknown")
    if not sandbox_info.get("sandbox_available"):
        reasons.append("terminal_sandbox_unavailable_or_userns_blocked")
    available = not reasons
    return {
        "auto_mode_available": available,
        "requested_mode": "auto",
        "effective_status": "available" if available else "unavailable",
        "reasons": reasons,
        "note": (
            "Auto mode requires agy >= 1.3.5 on Linux and working unprivileged user namespaces "
            "(either unconfined or a narrow, root-owned, application-specific AppArmor profile "
            "per docs/operations/omnigent.md). Never disable AppArmor globally."
        ),
    }


def _dedupe_extend(existing: list, additions: tuple[str, ...] | list[str]) -> list:
    out = list(existing)
    for item in additions:
        if item not in out:
            out.append(item)
    return out


def validate_settings(data: dict) -> list[str]:
    """Validate an Antigravity ``settings.json`` dict against RootedOps safety rules."""
    errors = []
    if not isinstance(data, dict):
        return ["settings.json must be a JSON object"]
    mode = data.get("agentMode")
    if mode is not None:
        if mode in FORBIDDEN_MODES:
            errors.append(f"forbidden agentMode {mode!r}; turbo/bypass modes are never allowed")
        elif mode not in AUTO_MODE_VALUES:
            errors.append(f"unsupported agentMode {mode!r}")
    if "enableTerminalSandbox" in data and not isinstance(data["enableTerminalSandbox"], bool):
        errors.append("enableTerminalSandbox must be a boolean")
    perms = data.get("permissions")
    if perms is not None:
        if not isinstance(perms, dict):
            errors.append("permissions must be an object")
        else:
            for bucket in ("allow", "ask", "deny"):
                val = perms.get(bucket)
                if val is not None and (not isinstance(val, list) or not all(isinstance(x, str) for x in val)):
                    errors.append(f"permissions.{bucket} must be a list of strings")
            for rule in perms.get("allow") or ():
                if rule in FORBIDDEN_ALLOW_RULES:
                    errors.append(f"blanket allow rule rejected: {rule!r}")
    trusted = data.get("trustedWorkspaces")
    if trusted is not None and (not isinstance(trusted, list) or not all(isinstance(x, str) for x in trusted)):
        errors.append("trustedWorkspaces must be a list of path strings")
    return errors


def merge_settings(
    existing: dict | None,
    *,
    home: Path,
    trusted_roots: tuple[str, ...] | list[str] = (),
    auto_mode_available: bool = True,
    requested_mode: str = "auto",
) -> tuple[dict, dict]:
    """Idempotently merge RootedOps persistent sandboxed auto mode into settings.json."""
    if requested_mode in FORBIDDEN_MODES or requested_mode not in AUTO_MODE_VALUES:
        raise AntigravityConfigError("mode_refused", f"requested agentMode is not permitted: {requested_mode!r}")
    if existing is None:
        data: dict = {}
    elif isinstance(existing, dict):
        data = json.loads(json.dumps(existing))
    else:
        raise AntigravityConfigError("settings_invalid", "existing settings.json must be a JSON object")

    report: dict = {"mode_applied": None, "mode_status": "applied", "added_allow": [], "added_ask": [],
                    "added_deny": [], "added_trusted_workspaces": []}

    if requested_mode == "auto" and not auto_mode_available:
        report["mode_status"] = "unavailable_kept_existing"
        # Do not silently claim auto mode is active when sandbox is unavailable.
    else:
        data["agentMode"] = requested_mode
        report["mode_applied"] = requested_mode
    data["enableTerminalSandbox"] = True

    perms = dict(data.get("permissions") or {})
    if not isinstance(perms, dict):
        raise AntigravityConfigError("settings_invalid", "existing permissions must be a JSON object")
    orig_allow = list(perms.get("allow") or [])
    orig_ask = list(perms.get("ask") or [])
    orig_deny = list(perms.get("deny") or [])

    new_allow = _dedupe_extend(orig_allow, DEFAULT_ALLOW_RULES)
    new_ask = _dedupe_extend(orig_ask, DEFAULT_ASK_RULES)
    new_deny = _dedupe_extend(orig_deny, DEFAULT_DENY_RULES)
    report["added_allow"] = [r for r in new_allow if r not in orig_allow]
    report["added_ask"] = [r for r in new_ask if r not in orig_ask]
    report["added_deny"] = [r for r in new_deny if r not in orig_deny]
    perms["allow"] = new_allow
    perms["ask"] = new_ask
    perms["deny"] = new_deny
    data["permissions"] = perms

    managed_root = str((home / "omnigent-workspaces").resolve(strict=False))
    roots = [managed_root, *(str(Path(r).expanduser().resolve(strict=False)) for r in trusted_roots)]
    orig_trusted = list(data.get("trustedWorkspaces") or [])
    new_trusted = _dedupe_extend(orig_trusted, roots)
    report["added_trusted_workspaces"] = [r for r in new_trusted if r not in orig_trusted]
    data["trustedWorkspaces"] = new_trusted

    errs = validate_settings(data)
    if errs:
        raise AntigravityConfigError("settings_invalid", "merged settings failed validation", errors=errs)
    return data, report


def read_settings(path: Path) -> dict | None:
    if not path.exists():
        return None
    if path.is_symlink():
        raise AntigravityConfigError("settings_symlink_refused", f"refusing symlinked settings file: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise AntigravityConfigError("settings_unreadable", f"could not parse {path}: {exc}") from None
    if not isinstance(data, dict):
        raise AntigravityConfigError("settings_invalid", f"{path} must hold a JSON object")
    return data


def atomic_write_settings(path: Path, data: dict, *, backup: bool = True) -> dict:
    if path.is_symlink():
        raise AntigravityConfigError("settings_symlink_refused", f"refusing symlinked target: {path}")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    backup_path = None
    if backup and path.is_file():
        bdir = backup_dir_for(path)
        bdir.mkdir(mode=0o700, parents=True, exist_ok=True)
        stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        backup_path = bdir / f"settings.json.{stamp}.bak"
        shutil.copy2(path, backup_path)
        os.chmod(backup_path, 0o600)
    payload = json.dumps(data, indent=2, sort_keys=True) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix="settings.json.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
    return {"settings_path": str(path), "backup_path": str(backup_path) if backup_path else None}


def rollback_settings(path: Path, backup_path: Path) -> dict:
    if not backup_path.is_file() or backup_path.is_symlink():
        raise AntigravityConfigError("backup_invalid", f"backup not found or symlinked: {backup_path}")
    data = read_settings(backup_path)
    errs = validate_settings(data)
    if errs:
        raise AntigravityConfigError("backup_invalid", "backup failed validation", errors=errs)
    res = atomic_write_settings(path, data, backup=False)
    res["restored_from"] = str(backup_path)
    return res


def inspect_omnigent_session_drift(home: Path, global_settings: dict | None) -> dict:
    """Compare per-session isolated agy-home settings against the global source."""
    root = home / ".omnigent" / "antigravity-native"
    global_mode = (global_settings or {}).get("agentMode")
    global_allow = set(((global_settings or {}).get("permissions") or {}).get("allow") or [])
    sessions = []
    if root.is_dir():
        for child in sorted(root.iterdir()):
            if child.name.startswith(".") or not child.is_dir():
                continue
            sp = child / "agy-home" / ".gemini" / "antigravity-cli" / "settings.json"
            if not sp.is_file() or sp.is_symlink():
                continue
            try:
                sdata = json.loads(sp.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                sessions.append({"session_dir": child.name, "error": "unreadable"})
                continue
            s_allow = set(((sdata or {}).get("permissions") or {}).get("allow") or [])
            only_in_session = sorted(s_allow - global_allow)
            sessions.append({
                "session_dir": child.name,
                "agentMode": sdata.get("agentMode"),
                "enableTerminalSandbox": sdata.get("enableTerminalSandbox"),
                "allow_rule_count": len(s_allow),
                "session_only_allow_rules": only_in_session,
                "drifted_from_global": bool(only_in_session) or sdata.get("agentMode") != global_mode,
            })
    return {
        "omnigent_agy_root": str(root),
        "session_count": len(sessions),
        "drifted_count": sum(1 for s in sessions if s.get("drifted_from_global")),
        "sessions": sessions,
    }


def diagnose(home: Path | None = None, *, settings_path: Path | None = None) -> dict:
    resolved_home = home or Path.home()
    sp = settings_path or settings_path_for(resolved_home)
    account = pwd.getpwuid(os.geteuid()).pw_name
    global_settings = None
    settings_error = None
    validation_errors: list[str] = []
    if sp.exists():
        try:
            global_settings = read_settings(sp)
            validation_errors = validate_settings(global_settings)
        except AntigravityConfigError as exc:
            settings_error = exc.as_dict()
    file_mode = oct(stat.S_IMODE(sp.stat().st_mode)) if sp.exists() and not sp.is_symlink() else None
    agy_info = probe_agy_cli(resolved_home)
    sandbox_info = probe_sandbox_environment()
    auto_status = evaluate_auto_mode_availability(agy_info, sandbox_info)
    drift = inspect_omnigent_session_drift(resolved_home, global_settings)
    return {
        "observed_at": utc_now(),
        "linux_account": account,
        "home": str(resolved_home),
        "settings_path": str(sp),
        "settings_exists": sp.exists(),
        "settings_mode": file_mode,
        "settings_error": settings_error,
        "validation_errors": validation_errors,
        "effective_agent_mode": (global_settings or {}).get("agentMode"),
        "effective_enable_terminal_sandbox": (global_settings or {}).get("enableTerminalSandbox"),
        "effective_allow_rule_count": len(((global_settings or {}).get("permissions") or {}).get("allow") or []),
        "effective_ask_rule_count": len(((global_settings or {}).get("permissions") or {}).get("ask") or []),
        "effective_deny_rule_count": len(((global_settings or {}).get("permissions") or {}).get("deny") or []),
        "agy_cli": agy_info,
        "sandbox": sandbox_info,
        "auto_mode": auto_status,
        "omnigent_session_drift": drift,
    }


# ------------------------------------------------------------- launch guard
#
# Omnigent 0.24.0 appends ``--dangerously-skip-permissions`` to agy when a
# launch is headless (``omnigent antigravity`` without a TTY), when the agent
# spec sets ``permission_mode: bypassPermissions``, or when a create/scheduled
# task requests the ``skip`` mode (harnesses/antigravity_native/launch.py
# ``should_skip_permissions``; unchanged through v0.27.0.dev20261218). The
# guard is an account-local wrapper placed first on the runner service PATH
# that refuses that flag with an explicit error instead of running agy with
# every permission auto-approved. It is a guardrail against accidental
# unattended launches by Omnigent, not a security boundary against the account
# itself.

GUARD_MARKER = "# rootedops-agy-launch-guard v1"
GUARD_REFUSAL_EXIT = 126
FORBIDDEN_AGY_FLAGS = ("--dangerously-skip-permissions",)
RUNNER_UNIT = "omnigent-host.service"
DROPIN_NAME = "rootedops-agy-guard.conf"


def guard_paths(home: Path) -> dict:
    return {
        "guard_dir": home / ".local" / "lib" / "rootedops" / "agy-guard",
        "wrapper": home / ".local" / "lib" / "rootedops" / "agy-guard" / "agy",
        "receipt": home / ".local" / "lib" / "rootedops" / "agy-guard" / "guard.json",
        "unit": home / ".config" / "systemd" / "user" / RUNNER_UNIT,
        "dropin": home / ".config" / "systemd" / "user" / (RUNNER_UNIT + ".d") / DROPIN_NAME,
    }


def _shell_quote(value: str) -> str:
    return "'" + value.replace("'", "'\\''") + "'"


def render_guard_wrapper(real_agy: Path) -> str:
    cases = "|".join(f"{flag}|{flag}=*" for flag in FORBIDDEN_AGY_FLAGS)
    return (
        "#!/bin/sh\n"
        f"{GUARD_MARKER}\n"
        "# Generated by scripts/ai_antigravity_config.py launch-guard; do not edit.\n"
        f"REAL={_shell_quote(str(real_agy))}\n"
        'for arg in "$@"; do\n'
        '  case "$arg" in\n'
        f"    {cases})\n"
        '      echo "rootedops-agy-guard: refusing Antigravity launch with $arg;'
        ' unattended permission bypass is not authorized" >&2\n'
        f"      exit {GUARD_REFUSAL_EXIT};;\n"
        "  esac\n"
        "done\n"
        'exec "$REAL" "$@"\n'
    )


def unit_path_value(unit_text: str) -> str | None:
    """The PATH the generated runner unit sets (last assignment wins)."""
    value = None
    for line in unit_text.splitlines():
        m = re.fullmatch(r'\s*Environment="PATH=([^"]*)"\s*', line)
        if m:
            value = m.group(1)
    return value


def render_dropin(guard_dir: Path, unit_path: str) -> str:
    parts = [str(guard_dir)] + [p for p in dict.fromkeys(unit_path.split(":")) if p and p != str(guard_dir)]
    return (f"{GUARD_MARKER}\n# Generated by scripts/ai_antigravity_config.py launch-guard; do not edit.\n"
            f'[Service]\nEnvironment="PATH={":".join(parts)}"\n')


def resolve_real_agy(path_value: str, guard_dir: Path) -> Path | None:
    for entry in path_value.split(":"):
        if not entry or Path(entry) == guard_dir:
            continue
        candidate = Path(entry) / "agy"
        if candidate.is_file() and os.access(candidate, os.X_OK):
            text = b""
            try:
                with open(candidate, "rb") as handle:
                    text = handle.read(256)
            except OSError:
                continue
            if GUARD_MARKER.encode() in text:
                continue
            return candidate.resolve()
    return None


def _owned_generated(path: Path) -> bool:
    try:
        st = os.lstat(path)
        if stat.S_ISLNK(st.st_mode) or st.st_uid != os.getuid():
            return False
        return GUARD_MARKER in path.read_text(encoding="utf-8", errors="replace")[:512]
    except OSError:
        return False


def _write_private(path: Path, text: str, mode: int) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="." + path.name + ".", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def plan_launch_guard(home: Path) -> dict:
    paths = guard_paths(home)
    out = {"paths": {k: str(v) for k, v in paths.items()}, "problems": []}
    try:
        unit_text = paths["unit"].read_text(encoding="utf-8")
    except OSError:
        out["problems"].append("runner_unit_missing")
        return out
    path_value = unit_path_value(unit_text)
    if not path_value:
        out["problems"].append("runner_unit_has_no_path")
        return out
    real = resolve_real_agy(path_value, paths["guard_dir"])
    if real is None:
        out["problems"].append("agy_not_found_on_runner_path")
        return out
    for existing in (paths["wrapper"], paths["dropin"]):
        if existing.exists() and not _owned_generated(existing):
            out["problems"].append(f"refusing_to_replace_unmanaged_file:{existing}")
    out.update(real_agy=str(real), wrapper_text=render_guard_wrapper(real),
               dropin_text=render_dropin(paths["guard_dir"], path_value))
    return out


def install_launch_guard(home: Path, *, dry_run: bool = True) -> dict:
    plan = plan_launch_guard(home)
    if plan["problems"]:
        raise AntigravityConfigError("launch_guard_blocked", "cannot install the launch guard",
                                     problems=plan["problems"])
    paths = guard_paths(home)
    changed = []
    for key, text, mode in (("wrapper", plan["wrapper_text"], 0o700), ("dropin", plan["dropin_text"], 0o600)):
        current = paths[key].read_text(encoding="utf-8") if paths[key].exists() else None
        if current != text:
            changed.append(key)
            if not dry_run:
                _write_private(paths[key], text, mode)
    receipt = {"kind": "rootedops.agy_launch_guard", "installed_at": utc_now(), "real_agy": plan["real_agy"],
               "forbidden_flags": list(FORBIDDEN_AGY_FLAGS), "dropin": str(paths["dropin"])}
    if not dry_run and changed:
        _write_private(paths["receipt"], json.dumps(receipt, indent=2) + "\n", 0o600)
    return {"dry_run": dry_run, "changed": changed, "real_agy": plan["real_agy"],
            "activation": ["systemctl --user daemon-reload",
                           "# only when no session on this runner is active (operator step):",
                           "systemctl --user restart " + RUNNER_UNIT,
                           "python3 scripts/ai_antigravity_config.py launch-guard status"]}


def remove_launch_guard(home: Path, *, dry_run: bool = True) -> dict:
    paths = guard_paths(home)
    removed, refused = [], []
    for key in ("dropin", "wrapper", "receipt"):
        path = paths[key]
        if not path.exists():
            continue
        if key != "receipt" and not _owned_generated(path):
            refused.append(str(path))
            continue
        removed.append(str(path))
        if not dry_run:
            path.unlink()
    return {"dry_run": dry_run, "removed": removed, "refused": refused,
            "activation": ["systemctl --user daemon-reload", "systemctl --user restart " + RUNNER_UNIT]}


def launch_guard_status(home: Path, *, runner_pid: int | None = None) -> dict:
    """``active`` only when the running runner's PATH resolves agy to the guard."""
    paths = guard_paths(home)
    installed = _owned_generated(paths["wrapper"]) and _owned_generated(paths["dropin"])
    out = {"installed": installed, "runner_pid": runner_pid, "runner_path_guarded": None}
    if runner_pid:
        try:
            env = Path(f"/proc/{runner_pid}/environ").read_bytes().split(b"\0")
            path_value = next((e[5:].decode() for e in env if e.startswith(b"PATH=")), "")
            first = next((Path(d) for d in path_value.split(":")
                          if d and (Path(d) / "agy").is_file()), None)
            out["runner_path_guarded"] = first == paths["guard_dir"]
        except OSError:
            out["runner_path_guarded"] = None
    out["state"] = ("active" if installed and out["runner_path_guarded"] else
                    "installed_not_active" if installed else "absent")
    out["detached_antigravity_launch"] = "blocked" if out["state"] == "active" else "release_blocker"
    return out


def _runner_main_pid() -> int | None:
    try:
        proc = subprocess.run(["systemctl", "--user", "show", "-p", "MainPID", "--value", RUNNER_UNIT],
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10)
        pid = int((proc.stdout or "0").strip() or 0)
        return pid or None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--home", type=Path, default=Path.home())
    p.add_argument("--settings", type=Path, default=None)
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("diagnose", help="report account, sandbox, AppArmor, auto mode and Omnigent session drift")
    sub.add_parser("validate", help="validate settings.json against RootedOps safety rules")

    ap = sub.add_parser("apply", help="idempotently configure persistent sandboxed auto mode in settings.json")
    ap.add_argument("--mode", choices=AUTO_MODE_VALUES, default="auto")
    ap.add_argument("--trust-workspace", action="append", default=[])
    ap.add_argument("--dry-run", action="store_true")

    rb = sub.add_parser("rollback", help="restore a saved settings.json backup")
    rb.add_argument("--backup", type=Path, required=True)

    lg = sub.add_parser("launch-guard", help="refuse --dangerously-skip-permissions on the runner's agy")
    lg.add_argument("action", choices=("status", "install", "remove"))
    lg.add_argument("--apply", action="store_true", help="write files (default is a dry run)")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    sp = args.settings or settings_path_for(args.home)
    try:
        if args.command == "diagnose":
            out = diagnose(args.home, settings_path=sp)
        elif args.command == "validate":
            data = read_settings(sp)
            if data is None:
                raise AntigravityConfigError("settings_missing", f"settings.json not found: {sp}")
            errs = validate_settings(data)
            out = {"valid": not errs, "settings_path": str(sp), "errors": errs}
            print(json.dumps(out, indent=2, sort_keys=True))
            return 0 if not errs else 2
        elif args.command == "apply":
            existing = read_settings(sp)
            agy_info = probe_agy_cli(args.home)
            sandbox_info = probe_sandbox_environment()
            auto_status = evaluate_auto_mode_availability(agy_info, sandbox_info)
            merged, report = merge_settings(
                existing,
                home=args.home,
                trusted_roots=args.trust_workspace,
                auto_mode_available=auto_status["auto_mode_available"],
                requested_mode=args.mode,
            )
            if args.dry_run:
                out = {"dry_run": True, "auto_mode": auto_status, "report": report, "settings": merged}
            else:
                written = atomic_write_settings(sp, merged, backup=True)
                out = {"dry_run": False, "auto_mode": auto_status, "report": report, **written}
        elif args.command == "rollback":
            out = rollback_settings(sp, args.backup)
        elif args.command == "launch-guard":
            if args.action == "status":
                out = launch_guard_status(args.home, runner_pid=_runner_main_pid())
            elif args.action == "install":
                out = install_launch_guard(args.home, dry_run=not args.apply)
            else:
                out = remove_launch_guard(args.home, dry_run=not args.apply)
        else:
            raise AntigravityConfigError("command_unknown", args.command)
    except AntigravityConfigError as exc:
        print(json.dumps(exc.as_dict(), indent=2, sort_keys=True), file=sys.stderr)
        return 2
    print(json.dumps(out, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
