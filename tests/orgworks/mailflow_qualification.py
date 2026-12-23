"""Matched MailFlow image qualification for the isolated evaluation harness.

A pair is accepted when it is exactly the historically accepted pair, or
exactly the pair recorded by a local build that passed the release test.
Mixed pairs are always rejected.
"""

import json
import os
import re
import stat
import sys
from pathlib import Path

REVISION = "5556e8246899263cec5be0e02c79a97ec7fbe701"
# Images accepted before the Test3 reinstall. Retained as historical evidence.
HISTORICAL = {
    "backend": "sha256:a2fae229253c61cff176331ba8fb245b4bc506ed1811611395d6b51958a36836",
    "frontend": "sha256:b1fb19666a6c24507064b5611d6693ecbaa5c07f66208c612d48793d256ff2d4",
}
IMAGE_ID = re.compile(r"sha256:[a-f0-9]{64}")


def write(receipt, revision, backend, frontend, node_base, frontend_base, baseline):
    if revision != REVISION:
        raise ValueError("revision is not the reviewed MailFlow revision")
    if not (IMAGE_ID.fullmatch(backend) and IMAGE_ID.fullmatch(frontend)):
        raise ValueError("image IDs must be full sha256 digests")
    path = Path(receipt)
    body = {
        "revision": revision,
        "images": {"backend": backend, "frontend": frontend},
        "bases": {"node": node_base, "frontend": frontend_base},
        "baseline_backend": baseline,
        "release_test": "passed",
    }
    temporary = path.with_suffix(".tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w") as output:
        json.dump(body, output, indent=2, sort_keys=True)
    os.replace(temporary, path)


def check(revision, backend, frontend, receipt=None):
    """Return how the pair is qualified, or None."""
    if revision != REVISION:
        return None
    pair = {"backend": backend, "frontend": frontend}
    if pair == HISTORICAL:
        return "historical"
    if not receipt:
        return None
    try:
        info = os.lstat(receipt)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            return None
        body = json.loads(Path(receipt).read_text())
        if (body["revision"], body["release_test"], body["images"]) != (revision, "passed", pair):
            return None
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return "local-build"


def main(argv):
    if len(argv) == 8 and argv[0] == "write":
        write(*argv[1:])
        return 0
    if len(argv) in (4, 5) and argv[0] == "check":
        result = check(*argv[1:])
        if result:
            print(result)
            return 0
        return 1
    print("usage: mailflow_qualification.py write|check ...", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
