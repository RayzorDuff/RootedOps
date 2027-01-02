"""Interpreter start-up hook arming the RootedOps gates. Any failure here aborts start-up (fail closed)."""
import sys

try:
    import rootedops_chat_claude
    import rootedops_chat_lock
    import rootedops_host_gate
    import rootedops_isolation
    import rootedops_launch
    import rootedops_runner_gate
    import rootedops_server_gate

    rootedops_launch.install()  # first, so it sees the unwrapped create_app signature
    rootedops_isolation.install()  # before the server gate, and it keeps the signature that gate reads
    rootedops_server_gate.install()
    rootedops_host_gate.install()
    rootedops_runner_gate.install()
    rootedops_chat_lock.install()
    rootedops_chat_claude.install()
except Exception as exc:  # noqa: BLE001 - never run unprotected on a configuration or patch problem
    sys.stderr.write(f"rootedops enforcement: {type(exc).__name__}: {exc}\n")
    raise SystemExit(78)
