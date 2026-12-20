"""Restricted server-side intake status, guided operator decisions, and bounded requeue."""

import hashlib
import hmac
import json
import re
import time
from urllib.parse import quote

from guided_decisions import (
    DECISION_NAMES,
    REFERENCE_RE,
    actor_authorized_for,
    actor_roles_for,
    evaluate_admission,
    normalize_actor,
)
from inbox import DecisionConflictError, StaleOrderRevisionError

MAX_DECISION_BODY_BYTES = 8192
MAX_IDENTITY_SKEW_SECONDS = 120
TOKEN_RE = re.compile(r'^[A-Za-z0-9_-]{43,128}$')
UNTRUSTED_AUTH_FIELDS = frozenset({'roles', 'actor_roles', 'authorized', 'actor_authorized'})


def _token_valid(environ, expected):
    if not expected:
        return False
    return hmac.compare_digest(
        environ.get('HTTP_AUTHORIZATION', '').encode(),
        ('Bearer ' + expected).encode(),
    )


def sign_operator_identity(actor, method, path, timestamp, signing_key):
    """Sign a server-verified operator identity assertion for proxy -> operator transport."""
    normalized = normalize_actor(actor)
    if not normalized:
        raise ValueError('Verified operator email required')
    if not isinstance(signing_key, str) or len(signing_key) < 32:
        raise ValueError('High-entropy operator identity signing key required')
    ts = str(int(timestamp))
    message = f'v1\n{ts}\n{method.upper()}\n{path}\n{normalized}'.encode()
    return hmac.digest(signing_key.encode(), message, 'sha256').hex()


def verify_operator_identity(environ, signing_key, *, now=None, max_skew_seconds=MAX_IDENTITY_SKEW_SECONDS):
    """Verify an HMAC-SHA256 server-signed operator identity assertion.

    Returns the verified lowercase email when valid, or None if absent/invalid.
    Never falls back to unsigned browser headers or request body claims.
    """
    if not isinstance(signing_key, str) or len(signing_key) < 32:
        return None
    raw_actor = environ.get('HTTP_X_OPERATOR_VERIFIED_ACTOR')
    raw_ts = environ.get('HTTP_X_OPERATOR_VERIFIED_TIMESTAMP')
    raw_sig = environ.get('HTTP_X_OPERATOR_VERIFIED_SIGNATURE')
    if not raw_actor or not raw_ts or not raw_sig:
        return None
    actor = normalize_actor(raw_actor)
    if not actor or not re.fullmatch(r'[0-9]{10,12}', str(raw_ts).strip()):
        return None
    if not re.fullmatch(r'[a-f0-9]{64}', str(raw_sig).strip()):
        return None
    ts = int(raw_ts)
    current = int(time.time()) if now is None else int(now)
    if abs(current - ts) > max_skew_seconds:
        return None
    method = environ.get('REQUEST_METHOD', '').upper()
    path = environ.get('PATH_INFO', '')
    expected = sign_operator_identity(actor, method, path, ts, signing_key)
    if not hmac.compare_digest(expected, str(raw_sig).strip()):
        return None
    return actor


def _match_actor_token(environ, actor_tokens):
    if not actor_tokens:
        return None
    auth = environ.get('HTTP_AUTHORIZATION', '')
    if not auth.startswith('Bearer '):
        return None
    presented = auth[len('Bearer '):].encode()
    matched = None
    for secret, email in actor_tokens.items():
        if hmac.compare_digest(presented, secret.encode()):
            matched = email
    return matched


def _format_admission_report(report, erp_origin):
    # Only the configured operator route receives authenticated ERP links.
    # Keep raw receipts, customer data and processor IDs private.
    details = report.pop('ledger', {})
    report['inventory'] = {
        k: details.get(k)
        for k in ('held_units', 'shipped_units', 'reservation_confirmed', 'inventory_committed')
    }
    report['erp_links'] = {
        k: bool(details.get(k))
        for k in ('sales_order', 'sales_invoice', 'payment_entry')
    }
    if erp_origin:
        report['erp_documents'] = {
            key: erp_origin + '/app/' + key.replace('_', '-') + '/' + quote(details[key], safe='')
            for key, present in report['erp_links'].items()
            if present
        }
    return report


def _load_order_state(inbox, mp, key, summarize, ledger, config, actor, erp_origin):
    raw_receipts = inbox.order_status(key)
    raw_ledger = ledger(mp, key)
    base = summarize(raw_receipts, raw_ledger)
    receipts = raw_receipts if isinstance(raw_receipts, list) else []
    mp_ledger = raw_ledger if isinstance(raw_ledger, dict) else {}
    raw_order, identity, payload = (None, None, None)
    if hasattr(inbox, 'latest_order_context'):
        try:
            ctx = inbox.latest_order_context(key)
            if isinstance(ctx, tuple) and len(ctx) == 3:
                raw_order, identity, payload = ctx
        except Exception:
            raw_order, identity, payload = None, None, None
    decisions = []
    if hasattr(inbox, 'order_decisions'):
        try:
            rows = inbox.order_decisions(key)
            if isinstance(rows, list):
                decisions = rows
        except Exception:
            decisions = []
    enriched = evaluate_admission(
        base,
        receipts=receipts,
        ledger=mp_ledger,
        raw_order=raw_order,
        payload=payload,
        config=config,
        decisions=decisions,
        actor=actor,
        site=key[1],
        order_id=key[2],
    )
    return _format_admission_report(enriched, erp_origin), receipts, mp_ledger, raw_order, identity


def _parse_decision_body(environ):
    content_type = environ.get('CONTENT_TYPE', '').split(';')[0].strip().lower()
    if content_type != 'application/json':
        raise ValueError('JSON request body required')
    try:
        size = int(environ.get('CONTENT_LENGTH', ''))
    except ValueError as exc:
        raise ValueError('Explicit Content-Length required') from exc
    if not 0 < size <= MAX_DECISION_BODY_BYTES:
        raise ValueError('Decision payload exceeds size bounds')
    raw = environ['wsgi.input'].read(size)
    if len(raw) != size:
        raise ValueError('Truncated decision payload')
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError('Decision payload must be a JSON object')
    return data


def mount_operator_admission(
    webhooks,
    inbox,
    mp,
    site,
    token,
    summarize,
    ledger,
    *,
    erp_origin=None,
    config=None,
    decision_token=None,
    actor_tokens=None,
    identity_signing_key=None,
    resume_trigger=None,
):
    if not TOKEN_RE.fullmatch(token):
        raise ValueError('Use a dedicated high-entropy operator admission token')
    if decision_token is not None and not TOKEN_RE.fullmatch(decision_token):
        raise ValueError('Use a dedicated high-entropy operator decision token')
    if decision_token is not None and hmac.compare_digest(decision_token.encode(), token.encode()):
        raise ValueError('Operator decision token must be distinct from the read-only operator token')
    if identity_signing_key is not None and (not isinstance(identity_signing_key, str) or len(identity_signing_key) < 32):
        raise ValueError('Use a dedicated high-entropy operator identity signing key')
    normalized_actor_tokens = {}
    if actor_tokens is not None:
        if not isinstance(actor_tokens, dict):
            raise ValueError('Actor tokens must map high-entropy tokens to verified operator emails')
        for secret, email in actor_tokens.items():
            norm_email = normalize_actor(email)
            if not isinstance(secret, str) or not TOKEN_RE.fullmatch(secret) or not norm_email:
                raise ValueError('Each actor token requires a high-entropy token and verified operator email')
            if hmac.compare_digest(secret.encode(), token.encode()):
                raise ValueError('Actor token must be distinct from the shared read-only operator token')
            if decision_token is not None and hmac.compare_digest(secret.encode(), decision_token.encode()):
                raise ValueError('Actor token must be distinct from the proxy decision token')
            normalized_actor_tokens[secret] = norm_email
    prefix = '/operator/admission/'

    def application(environ, start_response):
        path = environ.get('PATH_INFO', '')
        if not path.startswith(prefix):
            return webhooks(environ, start_response)
        status, response = '404 Not Found', {'error': 'not_found'}
        read_valid = _token_valid(environ, token)
        token_actor = _match_actor_token(environ, normalized_actor_tokens)
        proxy_valid = bool(decision_token and _token_valid(environ, decision_token))
        signed_actor = verify_operator_identity(environ, identity_signing_key) if proxy_valid else None
        suffix = path[len(prefix):]
        match_status_or_retry = re.fullmatch(r'([1-9][0-9]{0,18})(?:/retry/([a-f0-9]{64}))?', suffix)
        match_decision = re.fullmatch(r'([1-9][0-9]{0,18})/decision', suffix)

        method = environ.get('REQUEST_METHOD')
        if not environ.get('QUERY_STRING'):
            if (read_valid or token_actor or proxy_valid) and match_status_or_retry and int(match_status_or_retry[1]) < 2**63:
                key = ('woocommerce', site, match_status_or_retry[1])
                try:
                    if method == 'GET' and not match_status_or_retry[2]:
                        verified_read_actor = token_actor or signed_actor
                        header_actor = environ.get('HTTP_X_OPERATOR_ACTOR')
                        if verified_read_actor and header_actor and normalize_actor(header_actor) != verified_read_actor:
                            status, response = '403 Forbidden', {
                                'error': 'spoofed_actor',
                                'message': 'Presented operator header disagrees with server-verified identity.',
                            }
                        else:
                            display_actor = verified_read_actor or header_actor
                            effective_config = config() if callable(config) else config
                            report, *_ = _load_order_state(
                                inbox, mp, key, summarize, ledger, effective_config, display_actor, erp_origin,
                            )
                            status, response = '200 OK', report
                    elif (method == 'POST' and match_status_or_retry[2]
                          and environ.get('CONTENT_LENGTH', '') in ('', '0')):
                        if (inbox.requeue_held_order(key, match_status_or_retry[2])
                                or inbox.requeue_routine_finance(key, match_status_or_retry[2])):
                            triggered = False
                            if callable(resume_trigger):
                                try:
                                    triggered = bool(resume_trigger(key, match_status_or_retry[2]))
                                except Exception:
                                    triggered = False
                            status, response = '202 Accepted', {
                                'state': 'pending',
                                'resumption': {'queued': True, 'triggered': triggered},
                            }
                        else:
                            status, response = '409 Conflict', {'error': 'receipt_requires_review'}
                except Exception:
                    status, response = '503 Service Unavailable', {'error': 'admission_status_unavailable'}
            elif match_decision and int(match_decision[1]) < 2**63 and method == 'POST':
                verified_actor = token_actor or signed_actor
                if verified_actor:
                    key = ('woocommerce', site, match_decision[1])
                    try:
                        body = _parse_decision_body(environ)
                    except (ValueError, json.JSONDecodeError):
                        status, response = '400 Bad Request', {
                            'error': 'invalid_decision_request',
                            'message': 'Provide a valid JSON decision payload.',
                        }
                    else:
                        status, response = _handle_decision(
                            environ, body, key, inbox, mp, summarize, ledger,
                            config, erp_origin, resume_trigger, verified_actor=verified_actor,
                        )
                elif read_valid or proxy_valid:
                    # Shared read-only token or unsigned browser actor headers cannot authorize decisions.
                    status, response = '403 Forbidden', {
                        'error': 'unverified_operator_identity',
                        'message': 'Server-verified operator identity is required to submit an admission decision.',
                    }

        raw_body = json.dumps(response, default=str).encode()
        start_response(
            status,
            [
                ('Content-Type', 'application/json'),
                ('Cache-Control', 'no-store'),
                ('Content-Length', str(len(raw_body))),
            ],
        )
        return [raw_body]

    return application


def _handle_decision(environ, body, key, inbox, mp, summarize, ledger, config, erp_origin, resume_trigger, *, verified_actor):
    if UNTRUSTED_AUTH_FIELDS & set(body):
        return '400 Bad Request', {
            'error': 'untrusted_authorization_fields',
            'message': 'Role or authorization labels must not be supplied by the browser.',
        }

    event_id = body.get('event_id')
    revision = body.get('revision')
    decision = body.get('decision')
    policy_id = body.get('policy_id')
    policy_version = body.get('policy_version')
    commercial_sha256 = body.get('commercial_sha256')
    reason = body.get('reason')
    supporting_reference = body.get('supporting_reference') or ''

    actor = normalize_actor(verified_actor)
    if not actor:
        return '403 Forbidden', {
            'error': 'unverified_operator_identity',
            'message': 'A server-verified operator email identity is required to submit an admission decision.',
            'required_roles': [],
        }

    # Cross-check any browser-provided actor hint so spoofed actors are explicitly rejected.
    header_actor = environ.get('HTTP_X_OPERATOR_ACTOR')
    body_actor = body.get('actor')
    if header_actor is not None and str(header_actor).strip() and normalize_actor(header_actor) != actor:
        return '403 Forbidden', {
            'error': 'spoofed_actor',
            'message': 'Browser-provided operator header disagrees with server-verified identity.',
        }
    if body_actor is not None and str(body_actor).strip() and normalize_actor(body_actor) != actor:
        return '403 Forbidden', {
            'error': 'spoofed_actor',
            'message': 'Browser-provided actor field disagrees with server-verified identity.',
        }

    if (not isinstance(event_id, str) or not re.fullmatch(r'[a-f0-9]{64}', event_id)
            or type(revision) is not int or revision <= 0
            or decision not in DECISION_NAMES
            or not isinstance(policy_id, str) or not policy_id.strip() or len(policy_id) > 128
            or type(policy_version) is not int or policy_version <= 0
            or (commercial_sha256 is not None and (
                not isinstance(commercial_sha256, str)
                or not re.fullmatch(r'[a-f0-9]{64}', commercial_sha256)))
            or not isinstance(reason, str) or not 3 <= len(reason.strip()) <= 500
            or not isinstance(supporting_reference, str)
            or not REFERENCE_RE.fullmatch(supporting_reference.strip())):
        return '400 Bad Request', {
            'error': 'invalid_decision_request',
            'message': 'Decision requires exact revision, receipt digest, policy identity/version, and a 3–500 character reason.',
        }

    try:
        effective_config = config() if callable(config) else config
        report, receipts, _, _, _ = _load_order_state(
            inbox, mp, key, summarize, ledger, effective_config, actor, erp_origin,
        )
    except Exception:
        return '503 Service Unavailable', {'error': 'admission_status_unavailable'}

    if not receipts:
        return '409 Conflict', {
            'error': 'order_not_found_in_inbox',
            'message': 'No authenticated WooCommerce receipt exists for this order yet.',
        }

    latest = max(enumerate(receipts), key=lambda pair: (pair[1]['revision'], pair[0]))[1]
    if latest['revision'] != revision or latest['event_id'] != event_id:
        return '409 Conflict', {
            'error': 'stale_order_revision',
            'message': 'This order has changed since you loaded it. Refresh admission to review the latest revision.',
            'current_revision': latest['revision'],
            'current_event_id': latest['event_id'],
        }

    if report.get('fulfillment_prerequisites_verified'):
        return '409 Conflict', {
            'error': 'already_admitted',
            'message': 'This order is already ready for fulfillment.',
        }

    expected_digest = (report.get('order_identity') or {}).get('commercial_sha256')
    if expected_digest is not None and commercial_sha256 != expected_digest:
        return '409 Conflict', {
            'error': 'stale_commercial_digest',
            'message': 'Order commercial totals or items changed. Refresh admission before deciding.',
        }
    if expected_digest is None and commercial_sha256 is not None:
        return '409 Conflict', {
            'error': 'stale_commercial_digest',
            'message': 'Unexpected commercial digest for this order revision.',
        }

    # Idempotent replay if the exact decision was already accepted for this receipt.
    active = report.get('active_decision')
    if active and active.get('revision') == revision and active.get('event_id') == event_id:
        if (active.get('decision') == decision
                and active.get('policy_id') == policy_id.strip()
                and int(active.get('policy_version')) == policy_version):
            return '200 OK', {
                'status': 'duplicate_accepted',
                'idempotent': True,
                'decision': active,
                'resumption': {'queued': active.get('status') == 'approved', 'triggered': False},
            }
        return '409 Conflict', {
            'error': 'decision_conflict',
            'message': 'A different decision was already recorded for this order revision.',
            'active_decision': active,
        }

    blocker = report.get('blocker') or {}
    if report.get('operational_state') != 'decision_required':
        return '409 Conflict', {
            'error': 'decision_not_allowed',
            'message': blocker.get('explanation') or report.get('summary') or 'This order is not eligible for a guided operational decision.',
            'operational_state': report.get('operational_state'),
        }

    option = next(
        (opt for opt in (blocker.get('allowed_decisions') or []) if opt.get('decision') == decision),
        None,
    )
    if not option:
        return '409 Conflict', {
            'error': 'decision_not_allowed',
            'message': f'Decision "{decision}" is not permitted for the current order blocker.',
        }

    if option.get('policy_id') != policy_id.strip() or int(option.get('policy_version')) != policy_version:
        return '409 Conflict', {
            'error': 'policy_version_mismatch',
            'message': 'The active reviewed policy has changed. Refresh admission before approving.',
        }

    actor_roles = actor_roles_for(actor, effective_config)
    required_roles = option.get('required_roles') or []
    if not actor_authorized_for(actor_roles, required_roles):
        return '403 Forbidden', {
            'error': 'unauthorized_actor',
            'message': (
                f'Account "{actor}" does not hold delegated authority '
                f'({", ".join(required_roles)}) for this decision.'
            ),
            'required_roles': required_roles,
        }

    policy_reference = (blocker.get('policy') or {}).get('review_reference') or option['policy_id']
    record_status = 'escalated' if decision == 'escalate_administrator' else 'approved'

    try:
        outcome, saved = inbox.record_operator_decision(
            key,
            revision=revision,
            event_id=event_id,
            commercial_sha256=expected_digest,
            blocker_code=blocker['code'],
            decision=decision,
            treatment=option.get('treatment'),
            policy_id=option['policy_id'],
            policy_version=option['policy_version'],
            policy_reference=policy_reference,
            actor=actor,
            actor_roles=actor_roles,
            reason=reason.strip(),
            supporting_reference=supporting_reference.strip(),
            status=record_status,
        )
    except StaleOrderRevisionError as exc:
        return '409 Conflict', {'error': 'stale_order_revision', 'message': str(exc)}
    except DecisionConflictError as exc:
        return '409 Conflict', {'error': 'decision_conflict', 'message': str(exc)}
    except Exception:
        return '503 Service Unavailable', {'error': 'decision_persistence_unavailable'}

    if outcome == 'duplicate':
        return '200 OK', {
            'status': 'duplicate_accepted',
            'idempotent': True,
            'decision': saved,
            'resumption': {'queued': record_status == 'approved', 'triggered': False},
        }

    triggered = False
    if record_status == 'approved' and callable(resume_trigger):
        try:
            triggered = bool(resume_trigger(key, event_id))
        except Exception:
            triggered = False

    return '202 Accepted', {
        'status': 'accepted',
        'idempotent': False,
        'decision': saved,
        'resumption': {
            'queued': record_status == 'approved',
            'triggered': triggered,
            'mode': 'immediate_and_background_cycle' if triggered else 'background_cycle',
        },
    }
