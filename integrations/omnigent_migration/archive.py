"""Safe read-only inspection and bounded extraction of official ChatGPT exports.

Supports both official ChatGPT `.zip` export archives and already-unpacked local
directories without ever mutating the original archive. Rejects path traversal,
absolute paths, symlinks, special files, excessive compression ratios, and
oversized archive members before reading content.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import os
from pathlib import Path, PurePosixPath
import re
import stat
import zipfile

from .redaction import ensure_private_dir

DEFAULT_MAX_MEMBER_BYTES = 256 * 1024 * 1024  # 256 MiB per file
DEFAULT_MAX_TOTAL_BYTES = 2 * 1024 * 1024 * 1024  # 2 GiB total uncompressed
DEFAULT_MAX_MEMBER_COUNT = 25_000
DEFAULT_MAX_COMPRESSION_RATIO = 200.0

CONVERSATION_FILE_RE = re.compile(r"^conversations(?:-(\d+))?\.json$")
KNOWN_ACCOUNT_META_FILES = frozenset(
    {
        "user.json",
        "shared_conversations.json",
        "message_feedback.json",
        "model_comparisons.json",
        "export_manifest.json",
        "chat.html",
        "index.html",
    }
)


class UnsafeArchiveError(ValueError):
    """Raised when an export archive contains unsafe or malformed members."""


@dataclass(frozen=True)
class ArchiveMemberInfo:
    """Validated metadata for one member in a ChatGPT export archive."""

    relpath: str
    size: int
    is_dir: bool = False


def validate_member_relpath(raw_name: str) -> str:
    """Validate and normalize a relative archive member path, rejecting traversal."""
    if not raw_name or "\x00" in raw_name:
        raise UnsafeArchiveError(f"Invalid archive member name: {raw_name!r}")
    normalized_raw = raw_name.replace("\\", "/")
    if normalized_raw.startswith("/") or re.match(r"^[A-Za-z]:", normalized_raw):
        raise UnsafeArchiveError(f"Absolute path forbidden in archive: {raw_name!r}")
    pure = PurePosixPath(normalized_raw)
    clean_parts: list[str] = []
    for part in pure.parts:
        if part in ("", "."):
            continue
        if part == "..":
            raise UnsafeArchiveError(f"Path traversal forbidden in archive: {raw_name!r}")
        clean_parts.append(part)
    if not clean_parts:
        raise UnsafeArchiveError(f"Empty normalized archive member path: {raw_name!r}")
    return "/".join(clean_parts)


def _zip_info_is_symlink(info: zipfile.ZipInfo) -> bool:
    unix_mode = (info.external_attr >> 16) & 0o170000
    return unix_mode == stat.S_IFLNK


def _zip_info_is_special_file(info: zipfile.ZipInfo) -> bool:
    unix_mode = (info.external_attr >> 16) & 0o170000
    if unix_mode == 0:
        return False
    return unix_mode not in (stat.S_IFREG, stat.S_IFDIR)


def _conversation_sort_key(relpath: str) -> tuple[int, int, str]:
    name = PurePosixPath(relpath).name
    match = CONVERSATION_FILE_RE.fullmatch(name)
    if not match:
        return (2, 0, relpath)
    if match.group(1) is None:
        return (0, -1, relpath)
    return (1, int(match.group(1)), relpath)


class ExportArchive:
    """Read-only accessor over a validated ChatGPT export ZIP or local directory."""

    def __init__(
        self,
        source_path: Path,
        *,
        max_member_bytes: int = DEFAULT_MAX_MEMBER_BYTES,
        max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
        max_member_count: int = DEFAULT_MAX_MEMBER_COUNT,
        max_compression_ratio: float = DEFAULT_MAX_COMPRESSION_RATIO,
    ) -> None:
        self.source_path = source_path
        self.max_member_bytes = max_member_bytes
        self.max_total_bytes = max_total_bytes
        self.max_member_count = max_member_count
        self.max_compression_ratio = max_compression_ratio
        self._zip: zipfile.ZipFile | None = None
        self._is_dir = False
        self._members: dict[str, ArchiveMemberInfo] = {}
        self._zip_name_map: dict[str, str] = {}
        self._root_prefix: str = ""
        self._open_and_validate()

    def _open_and_validate(self) -> None:
        if self.source_path.is_symlink():
            raise UnsafeArchiveError(f"Refusing symlinked archive source: {self.source_path}")
        if not self.source_path.exists():
            raise FileNotFoundError(f"ChatGPT export not found: {self.source_path}")
        info = self.source_path.lstat()
        if stat.S_ISDIR(info.st_mode):
            self._is_dir = True
            self._scan_directory()
        elif stat.S_ISREG(info.st_mode):
            self._scan_zip()
        else:
            raise UnsafeArchiveError(f"Unsupported archive source type: {self.source_path}")
        self._detect_root_prefix()

    def _scan_zip(self) -> None:
        try:
            zf = zipfile.ZipFile(self.source_path, mode="r")
        except zipfile.BadZipFile as exc:
            raise UnsafeArchiveError(f"Malformed ZIP archive {self.source_path}: {exc}") from exc
        self._zip = zf
        entries = zf.infolist()
        if len(entries) > self.max_member_count:
            self.close()
            raise UnsafeArchiveError(
                f"Archive exceeds maximum member count ({len(entries)} > {self.max_member_count})"
            )
        total_bytes = 0
        for item in entries:
            if _zip_info_is_symlink(item):
                self.close()
                raise UnsafeArchiveError(f"Symlink forbidden in archive: {item.filename!r}")
            if _zip_info_is_special_file(item):
                self.close()
                raise UnsafeArchiveError(f"Special file forbidden in archive: {item.filename!r}")
            if item.is_dir():
                if item.filename.strip("/"):
                    validate_member_relpath(item.filename)
                continue
            rel = validate_member_relpath(item.filename)
            if rel in self._members:
                self.close()
                raise UnsafeArchiveError(f"Duplicate archive member path: {rel!r}")
            if item.file_size < 0 or item.file_size > self.max_member_bytes:
                self.close()
                raise UnsafeArchiveError(
                    f"Archive member {rel!r} exceeds size limit ({item.file_size} bytes)"
                )
            total_bytes += item.file_size
            if total_bytes > self.max_total_bytes:
                self.close()
                raise UnsafeArchiveError(
                    f"Archive exceeds total uncompressed size limit ({total_bytes} bytes)"
                )
            if item.compress_size > 0 and item.file_size > 1024 * 1024:
                ratio = item.file_size / item.compress_size
                if ratio > self.max_compression_ratio:
                    self.close()
                    raise UnsafeArchiveError(
                        f"Archive member {rel!r} exceeds safe compression ratio ({ratio:.1f}x)"
                    )
            self._members[rel] = ArchiveMemberInfo(relpath=rel, size=item.file_size, is_dir=False)
            self._zip_name_map[rel] = item.filename

    def _scan_directory(self) -> None:
        base = self.source_path.resolve()
        total_bytes = 0
        count = 0
        for root, dirs, files in os.walk(base, followlinks=False):
            root_path = Path(root)
            for dname in list(dirs):
                dpath = root_path / dname
                if dpath.is_symlink():
                    raise UnsafeArchiveError(f"Symlinked directory forbidden in export: {dpath}")
            for fname in files:
                fpath = root_path / fname
                if fpath.is_symlink():
                    raise UnsafeArchiveError(f"Symlinked file forbidden in export: {fpath}")
                st = fpath.lstat()
                if not stat.S_ISREG(st.st_mode):
                    raise UnsafeArchiveError(f"Special file forbidden in export: {fpath}")
                count += 1
                if count > self.max_member_count:
                    raise UnsafeArchiveError(
                        f"Export directory exceeds maximum file count ({count})"
                    )
                if st.st_size > self.max_member_bytes:
                    raise UnsafeArchiveError(
                        f"Export file {fpath.name!r} exceeds size limit ({st.st_size} bytes)"
                    )
                total_bytes += st.st_size
                if total_bytes > self.max_total_bytes:
                    raise UnsafeArchiveError(
                        f"Export directory exceeds total size limit ({total_bytes} bytes)"
                    )
                rel = validate_member_relpath(fpath.relative_to(base).as_posix())
                self._members[rel] = ArchiveMemberInfo(relpath=rel, size=st.st_size, is_dir=False)

    def _detect_root_prefix(self) -> None:
        """Detect if the export ZIP nests all files under one top-level folder."""
        candidates = [
            rel
            for rel in self._members
            if CONVERSATION_FILE_RE.fullmatch(PurePosixPath(rel).name)
        ]
        if not candidates:
            self._root_prefix = ""
            return
        parents = {PurePosixPath(rel).parent.as_posix() for rel in candidates}
        if len(parents) == 1:
            parent = next(iter(parents))
            self._root_prefix = "" if parent == "." else parent + "/"

    @property
    def is_zip(self) -> bool:
        return self._zip is not None

    @property
    def total_member_bytes(self) -> int:
        return sum(m.size for m in self._members.values())

    def archive_sha256(self) -> str | None:
        """Compute streaming SHA-256 of the source ZIP file without duplicating it."""
        if not self.is_zip:
            return None
        hasher = hashlib.sha256()
        with self.source_path.open("rb") as handle:
            while True:
                chunk = handle.read(65536)
                if not chunk:
                    break
                hasher.update(chunk)
        return hasher.hexdigest()

    def sha256_member(self, relpath: str) -> str:
        """Compute streaming SHA-256 of one validated archive member without copying the archive."""
        if relpath not in self._members:
            raise FileNotFoundError(f"Archive member not found: {relpath}")
        hasher = hashlib.sha256()
        read_total = 0
        if self._is_dir:
            target = (self.source_path.resolve() / relpath).resolve()
            base = self.source_path.resolve()
            if not target.is_relative_to(base):
                raise UnsafeArchiveError(f"Resolved path escapes export root: {relpath}")
            with target.open("rb") as handle:
                while True:
                    chunk = handle.read(65536)
                    if not chunk:
                        break
                    read_total += len(chunk)
                    if read_total > self.max_member_bytes:
                        raise UnsafeArchiveError(
                            f"Archive member {relpath!r} exceeds size limit"
                        )
                    hasher.update(chunk)
        else:
            assert self._zip is not None
            raw_name = self._zip_name_map[relpath]
            with self._zip.open(raw_name, "r") as handle:
                while True:
                    chunk = handle.read(65536)
                    if not chunk:
                        break
                    read_total += len(chunk)
                    if read_total > self.max_member_bytes:
                        raise UnsafeArchiveError(
                            f"Archive member {relpath!r} expanded beyond declared size limit"
                        )
                    hasher.update(chunk)
        return hasher.hexdigest()

    def list_members(self) -> list[ArchiveMemberInfo]:
        """Return all validated non-directory archive members sorted by path."""
        return [self._members[k] for k in sorted(self._members)]

    def conversation_files(self) -> list[str]:
        """Return all `conversations.json` / `conversations-NNN.json` paths sorted cleanly."""
        matches: list[str] = []
        for rel in self._members:
            if self._root_prefix and not rel.startswith(self._root_prefix):
                continue
            sub = rel[len(self._root_prefix) :]
            if "/" not in sub and CONVERSATION_FILE_RE.fullmatch(sub):
                matches.append(rel)
        return sorted(matches, key=_conversation_sort_key)

    def find_root_file(self, filename: str) -> str | None:
        """Locate an optional root-level metadata file (e.g. ``user.json``)."""
        candidate = f"{self._root_prefix}{filename}"
        return candidate if candidate in self._members else None

    def attachment_members(self) -> list[ArchiveMemberInfo]:
        """Return non-JSON/HTML members that may represent bundled attachments or assets."""
        conv_set = set(self.conversation_files())
        out: list[ArchiveMemberInfo] = []
        for rel, info in sorted(self._members.items()):
            if rel in conv_set:
                continue
            sub = rel[len(self._root_prefix) :] if rel.startswith(self._root_prefix) else rel
            if "/" not in sub and sub in KNOWN_ACCOUNT_META_FILES:
                continue
            out.append(info)
        return out

    def read_bytes(self, relpath: str) -> bytes:
        """Read validated member bytes with strict bounds checking."""
        if relpath not in self._members:
            raise FileNotFoundError(f"Archive member not found: {relpath}")
        if self._is_dir:
            target = (self.source_path.resolve() / relpath).resolve()
            base = self.source_path.resolve()
            if not target.is_relative_to(base):
                raise UnsafeArchiveError(f"Resolved path escapes export root: {relpath}")
            data = target.read_bytes()
        else:
            assert self._zip is not None
            raw_name = self._zip_name_map[relpath]
            with self._zip.open(raw_name, "r") as handle:
                chunks: list[bytes] = []
                read_total = 0
                while True:
                    chunk = handle.read(65536)
                    if not chunk:
                        break
                    read_total += len(chunk)
                    if read_total > self.max_member_bytes:
                        raise UnsafeArchiveError(
                            f"Archive member {relpath!r} expanded beyond declared size limit"
                        )
                    chunks.append(chunk)
                data = b"".join(chunks)
        if len(data) > self.max_member_bytes:
            raise UnsafeArchiveError(f"Archive member {relpath!r} exceeds size limit")
        return data

    def extract_member_to_private_dir(self, relpath: str, dest_dir: Path) -> Path:
        """Safely extract one validated member to *dest_dir* with 0700/0600 permissions."""
        ensure_private_dir(dest_dir)
        clean_rel = validate_member_relpath(relpath)
        payload = self.read_bytes(clean_rel)
        target = (dest_dir / clean_rel).resolve()
        if not target.is_relative_to(dest_dir.resolve()):
            raise UnsafeArchiveError(f"Extraction target escapes private directory: {relpath}")
        ensure_private_dir(target.parent)
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(payload)
        finally:
            os.chmod(target, 0o600)
        return target

    def close(self) -> None:
        if self._zip is not None:
            self._zip.close()
            self._zip = None

    def __enter__(self) -> ExportArchive:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()
