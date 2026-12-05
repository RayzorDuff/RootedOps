"""Check the local adapter prerequisites without generating a prompt."""

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from ollama_handoff import (
    DEFAULT_MODEL, HandoffError, isolated_env, private_log_dir,
    verify_model, verify_opencode,
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check-models", action="store_true", help="run the default checks")
    parser.add_argument("--fix-config", action="store_true", help="describe remediation without changing configuration")
    parser.add_argument("--quiet", action="store_true")
    parser.add_argument("--model", default=os.environ.get("OPENCODE_MODEL") or DEFAULT_MODEL)
    args = parser.parse_args()
    if args.fix_config:
        print("Use OpenCode 2.4.4 and a trusted local Ollama with cloud disabled and the model installed.")
        return 0
    os.umask(0o077)
    try:
        binary = shutil.which("opencode")
        if binary is None:
            raise HandoffError("OpenCode 2.4.4 is required on PATH")
        verify_model(args.model)
        with tempfile.TemporaryDirectory(prefix="rootedops-doctor-") as temp:
            directory = str(Path(temp).resolve())
            verify_opencode(str(Path(binary).resolve()), directory,
                            isolated_env(directory, args.model, 16384))
        with tempfile.NamedTemporaryFile(dir=private_log_dir()):
            pass
    except HandoffError as exc:
        print(exc, file=sys.stderr)
        return 1
    except (OSError, subprocess.TimeoutExpired):
        print("Could not verify OpenCode or the private receipt directory", file=sys.stderr)
        return 1
    if not args.quiet:
        print(f"OpenCode 2.4.4, local Ollama model {args.model}, and receipt directory passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
