"""Unpack a sealed OrgWorks package into a new private staging directory."""

import argparse
import subprocess
import tarfile
from pathlib import Path

FILES = {
    "ledger.dump", "n8n-state.tgz", "protected-runtime.env", "RESTORE_POLICY",
    "OrgWorks.json", "orgworks-ledger-synthetic-mailbox.json",
    "orgworks-ledger-synthetic-worker.json", "orgworks-synthetic-mailbox.json",
    "orgworks-synthetic-provisioning.json",
}


def unpack(package, identity, destination):
    destination.mkdir(mode=0o700)
    encrypted = ["age", "--decrypt", "--identity", str(identity), str(package)]
    # Complete authentication before exposing an unpacked directory.
    with (destination / "package.tar.gz").open("xb") as output:
        subprocess.run(encrypted, stdout=output, check=True)
    archive_path = destination / "package.tar.gz"
    with tarfile.open(archive_path, "r:gz") as archive:
        members = archive.getmembers()
        if (len(members) != len(FILES) or {member.name for member in members} != FILES
                or any(not member.isfile() for member in members)):
            raise ValueError("Unexpected OrgWorks recovery archive members")
        policy = archive.extractfile("RESTORE_POLICY").read(128)
        if policy != b"execution_authority=disabled\n":
            raise ValueError("OrgWorks recovery package lacks a safe restore policy")
        # Extract only exact regular file names without applying archive modes.
        import shutil
        for member in members:
            with archive.extractfile(member) as source, (destination / member.name).open("xb") as target:
                shutil.copyfileobj(source, target)
                (destination / member.name).chmod(0o600)
    archive_path.unlink()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for parameter in ("package", "identity", "destination"):
        parser.add_argument(parameter, type=Path)
    args = parser.parse_args()
    unpack(args.package, args.identity, args.destination)
