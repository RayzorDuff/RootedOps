"""Compare a private policy with the volatile authorization that activated it.

``deploy_commerce_release_b.py activate`` writes ``component:sha256`` to /run. systemd copies the policy and
the authorization at each start, so a policy edited after activation stops the worker until it is reviewed.
"""
import hashlib


def require(authorization, config, components):
    digest = hashlib.sha256(config.read_bytes()).hexdigest()
    try:
        recorded = authorization.read_text().strip()
    except (OSError, UnicodeError):
        raise SystemExit('Not authorized: the activation marker is missing or unreadable') from None
    if recorded not in {f'{component}:{digest}' for component in components}:
        raise SystemExit('Not authorized: the policy changed after activation. Review and activate it again')
