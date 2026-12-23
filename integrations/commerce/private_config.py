"""Private JSON configuration loader compatible with systemd LoadCredential=."""
import json
import os
from pathlib import Path
import stat

SYSTEMD_CREDENTIALS_ROOT = Path('/run/credentials')


def is_systemd_credential(path, metadata, *, expected_names=None):
    """Return True only when *path* is a root-owned systemd LoadCredential file.

    With ``DynamicUser=yes``, systemd places ``LoadCredential=`` files under
    ``/run/credentials/<unit>.service/<name>`` (directory mode ``0500``/``0550``,
    file mode ``0400``/``0440``, owned by root). Accepting ``0440`` only after
    verifying the entire root-owned, non-writable directory chain from
    ``/run/credentials`` preserves strict ``0600`` validation for ordinary files.
    """
    path = Path(path)
    directory = path.parent
    if ((expected_names is not None and path.name not in expected_names)
            or str(directory) != os.environ.get('CREDENTIALS_DIRECTORY')
            or directory.parent != SYSTEMD_CREDENTIALS_ROOT
            or not directory.name.endswith('.service')
            or metadata.st_uid != 0
            or stat.S_IMODE(metadata.st_mode) not in (0o400, 0o440)):
        return False
    for parent in (directory, *directory.parents):
        try:
            info = parent.lstat()
        except OSError:
            return False
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            return False
        if parent == directory and info.st_mode & 0o007:
            return False
    return True


def read_private_json(path, *, expected_credential_names=None, max_bytes=2_000_000, object_pairs_hook=None):
    """Open *path* safely (no symlinks), verify private or systemd credential mode, and parse JSON."""
    path = Path(path)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY)
    with os.fdopen(fd) as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > max_bytes:
            raise ValueError('Private regular JSON configuration required')
        if info.st_mode & 0o077 and not is_systemd_credential(
                path, info, expected_names=expected_credential_names):
            raise ValueError('Private regular JSON configuration required')
        return json.load(stream, object_pairs_hook=object_pairs_hook)
