"""Private filesystem helpers, local redaction, and secret detection."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile
from typing import Any

# Probable secret patterns checked locally before any data leaves the workstation.
# Findings are reported by rule name and count only, never by printing raw secret text.
PROBABLE_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("private_key_block", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
    ("openai_api_key", re.compile(r"\bsk-(?:proj-|live-|test-)?[A-Za-z0-9_-]{20,}\b")),
    ("github_pat", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b")),
    ("github_fine_grained_pat", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b")),
    ("aws_access_key_id", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("slack_token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b")),
    ("bearer_jwt", re.compile(r"\bBearer\s+eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")),
)


class PrivateFileError(ValueError):
    """Raised when a private file or directory violates safety or permission checks."""


def ensure_private_dir(path: Path) -> Path:
    """Create *path* with mode 0700 and refuse symlinked targets."""
    if path.is_symlink():
        raise PrivateFileError(f"Refusing symlinked directory: {path}")
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise PrivateFileError(f"Expected a regular directory: {path}")
    os.chmod(path, 0o700)
    return path


def verify_private_regular_file(path: Path, *, require_mode_0600: bool = True) -> Path:
    """Validate that *path* is an existing regular non-symlink file owned by the user."""
    if path.is_symlink() or not path.exists():
        raise PrivateFileError(f"Private file is missing or a symlink: {path}")
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise PrivateFileError(f"Private file must be a regular file: {path}")
    if info.st_uid != os.geteuid():
        raise PrivateFileError(f"Private file must be owned by current user: {path}")
    if require_mode_0600 and stat.S_IMODE(info.st_mode) != 0o600:
        raise PrivateFileError(
            f"Private file must have mode 0600 (got {oct(stat.S_IMODE(info.st_mode))}): {path}"
        )
    return path


def write_private_bytes(path: Path, payload: bytes) -> Path:
    """Atomically write *payload* to *path* with mode 0600 inside a mode-0700 parent."""
    if path.is_symlink():
        raise PrivateFileError(f"Refusing to write through symlink: {path}")
    ensure_private_dir(path.parent)
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp-", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, path)
        os.chmod(path, 0o600)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise
    return path


def write_private_text(path: Path, text: str) -> Path:
    """Atomically write UTF-8 text to *path* with mode 0600."""
    return write_private_bytes(path, text.encode("utf-8"))


def write_private_json(path: Path, data: Any) -> Path:
    """Atomically write canonical UTF-8 JSON to *path* with mode 0600."""
    rendered = json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    return write_private_text(path, rendered)


class RedactionRule:
    """A reviewed local regex redaction rule applied before payload generation."""

    def __init__(self, name: str, pattern: str, replacement: str = "[REDACTED]") -> None:
        if not name.strip():
            raise ValueError("redaction rule name must not be blank")
        if not pattern:
            raise ValueError(f"redaction rule {name!r} pattern must not be empty")
        self.name = name.strip()
        self.pattern_text = pattern
        self.replacement = replacement
        try:
            self._regex = re.compile(pattern)
        except re.error as exc:
            raise ValueError(f"invalid regex in redaction rule {name!r}: {exc}") from exc

    def apply(self, text: str) -> tuple[str, int]:
        """Replace all matches in *text* and return ``(new_text, count)``."""
        return self._regex.subn(self.replacement, text)


def apply_redaction_rules(
    text: str, rules: list[RedactionRule] | tuple[RedactionRule, ...]
) -> tuple[str, dict[str, int]]:
    """Apply all configured redaction rules in order and return replacement counts."""
    counts: dict[str, int] = {}
    current = text
    for rule in rules:
        current, replaced = rule.apply(current)
        if replaced:
            counts[rule.name] = counts.get(rule.name, 0) + replaced
    return current, counts


def scan_probable_secrets(text: str) -> dict[str, int]:
    """Return counts of probable secret patterns found in *text* without leaking values."""
    findings: dict[str, int] = {}
    for name, pattern in PROBABLE_SECRET_PATTERNS:
        matches = pattern.findall(text)
        if matches:
            findings[name] = len(matches)
    return findings


TEXT_ATTACHMENT_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".txt",
        ".md",
        ".markdown",
        ".rst",
        ".json",
        ".jsonl",
        ".csv",
        ".tsv",
        ".log",
        ".py",
        ".sh",
        ".bash",
        ".zsh",
        ".ps1",
        ".yml",
        ".yaml",
        ".toml",
        ".ini",
        ".cfg",
        ".conf",
        ".env",
        ".sql",
        ".xml",
        ".html",
        ".htm",
        ".css",
        ".js",
        ".mjs",
        ".ts",
        ".tsx",
        ".jsx",
        ".php",
        ".rb",
        ".go",
        ".rs",
        ".java",
        ".c",
        ".h",
        ".cpp",
        ".hpp",
        ".diff",
        ".patch",
    }
)


def is_redactable_text_filename(filename: str) -> bool:
    """Return True if *filename* has a known text extension safe for UTF-8 redaction."""
    suffix = Path(filename).suffix.lower()
    return suffix in TEXT_ATTACHMENT_EXTENSIONS


def redact_and_scan_attachment_bytes(
    filename: str,
    raw_bytes: bytes,
    rules: list[RedactionRule] | tuple[RedactionRule, ...],
) -> tuple[bytes, dict[str, int], dict[str, int], bool, str, str]:
    """Checksum, optionally redact, and secret-scan a selected bundled attachment.

    Text attachments are decoded as UTF-8, redacted with *rules*, and scanned
    for probable secrets. Binary attachments are preserved verbatim with
    checksums intact.

    Returns ``(processed_bytes, redaction_counts, secret_findings, is_text,
    source_sha256, output_sha256)``.
    """
    source_sha256 = hashlib.sha256(raw_bytes).hexdigest()
    if not is_redactable_text_filename(filename):
        return raw_bytes, {}, {}, False, source_sha256, source_sha256
    try:
        decoded = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        return raw_bytes, {}, {}, False, source_sha256, source_sha256

    redacted, redaction_counts = apply_redaction_rules(decoded, rules)
    secret_findings = scan_probable_secrets(redacted)
    processed_bytes = redacted.encode("utf-8")
    output_sha256 = hashlib.sha256(processed_bytes).hexdigest()
    return (
        processed_bytes,
        redaction_counts,
        secret_findings,
        True,
        source_sha256,
        output_sha256,
    )
