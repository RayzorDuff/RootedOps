"""May this agent start on this host? One answer for every way a managed worker is started (RootedOps #368).

The facts are Omnigent's own: the readiness each connected host reports for each harness, which its New session
dialog also uses. Nothing is probed or recorded here. Unlike that dialog, a managed launch fails closed: a harness
that is not signed in, or a host that reports nothing, is refused, because repository access is about to follow.
"""

import re

MANAGED_WORKSPACE = re.compile(r"/omnigent-workspaces/managed/[^/]+(/|$)")

REASONS = {
    "needs-auth": "is not signed in to its model provider on that host",
    "binary-missing": "is not installed on that host",
    "version-too-low": "is too old on that host",
    "tmux-unavailable": "needs a newer tmux on that host",
    "cli-unresponsive": "did not answer its version check on that host",
}


def is_managed(workspace):
    return bool(workspace) and MANAGED_WORKSPACE.search(str(workspace)) is not None


def refusal(harness, readiness):
    """Why ``harness`` (canonical name) must not start on a host reporting ``readiness``; None when it may."""
    if not harness or harness == "auto":
        return "the agent's harness cannot be determined; choose a specific agent"
    if not readiness:
        return "that host has not reported which agents it can run"
    state = readiness.get(harness)
    if state is True:
        return None
    return f"{harness} " + REASONS.get(state, "is not configured on that host")
