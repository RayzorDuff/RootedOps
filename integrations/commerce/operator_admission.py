"""Restricted server-side intake status, guided operator decisions, and bounded requeue."""

import hmac
import json
import re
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


def _token_valid(environ, expected):
    if not expected:
        return False
    return hmac.compare_digest(
        environ.get('HTTP_AUTHORIZATION', '').encode(),
        ('Bearer ' + expected).encode(),
    )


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
    resume_trigger=None,
):
    if not re.fullmatch(r'[A-Za-z0-9_-]{43,128}', token):
        raise ValueError('Use a dedicated high-entropy operator admission token')
    if decision_token is not None and not re.fullmatch(r'[A-Za-z0-9_-]{43,128}', decision_token):
        raise ValueError('Use a dedicated high-entropy operator decision token')
    prefix = '/operator/admission/'

    def application(environ, start_response):
        path = environ.get('PATH_INFO', '')
        if not path.startswith(prefix):
            return webhooks(environ, start_response)
        status, response = '404 Not Found', {'error': 'not_found'}
        read_valid = _token_valid(environ, token)
        write_valid = _token_valid(environ, decision_token or token)
        suffix = path[len(prefix):]
        match_status_or_retry = re.fullmatch(r'([1-9][0-9]{0,18})(?:/retry/([a-f0-9]{64}))?', suffix)
        match_decision = re.fullmatch(r'([1-9][0-9]{0,18})/decision', suffix)

        method = environ.get('REQUEST_METHOD')
        if not environ.get('QUERY_STRING'):
            if read_valid and match_status_or_retry and int(match_status_or_retry[1]) < 2**63:
                key = ('woocommerce', site, match_status_or_retry[1])
                try:
                    if method == 'GET' and not match_status_or_retry[2]:
                        header_actor = environ.get('HTTP_X_OPERATOR_ACTOR')
                        report, *_ = _load_order_state(
                            inbox, mp, key, summarize, ledger, config, header_actor, erp_origin,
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
            elif write_valid and match_decision and int(match_decision[1]) < 2**63 and method == 'POST':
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
                        config, erp_origin, resume_trigger,
                    )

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


def _handle_decision(environ, body, key, inbox, mp, summarize, ledger, config, erp_origin, resume_trigger):
    event_id = body.get('event_id')
    revision = body.get('revision')
    decision = body.get('decision')
    policy_id = body.get('policy_id')
    policy_version = body.get('policy_version')
    commercial_sha256 = body.get('commercial_sha256')
    reason = body.get('reason')
    supporting_reference = body.get('supporting_reference') or ''

    header_actor = environ.get('HTTP_X_OPERATOR_ACTOR')
    body_actor = body.get('actor')
    if header_actor and body_actor and normalize_actor(header_actor) != normalize_actor(body_actor):
        return '400 Bad Request', {
            'error': 'actor_mismatch',
            'message': 'Authenticated operator header and payload actor do not match.',
        }
    actor = normalize_actor(header_actor or body_actor)
    if not actor:
        return '403 Forbidden', {
            'error': 'unauthorized_actor',
            'message': 'A verified operator email identity is required to submit an admission decision.',
            'required_roles': [],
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
        report, receipts, _, _, _ = _load_order_state(
            inbox, mp, key, summarize, ledger, config, actor, erp_origin,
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

    actor_roles = actor_roles_for(actor, config)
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
