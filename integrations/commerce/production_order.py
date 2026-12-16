"""Production Woo order operation on the reviewed Woo/ERP/MP installation."""
import argparse
from datetime import datetime
import json
import os
import re
from pathlib import Path
from time import monotonic
from wsgiref.simple_server import make_server

from catalog_mapping import SUPPORTED_CATALOG_MODES, load_reviewed_cohort, merge_order_admission_config, validate_legacy_24_rollback
from clover_sandbox import CloverSandboxEvidence, CloverUnavailable
from customer_signals import ERPRequestError, request_erp_customer
from guided_decisions import DECISION_REVIEW_CODES, evaluate_admission, sign_decision_attestation
from inbox import ADMISSION_LIMIT_REVIEW, FINANCIAL_REVIEW_CODES, Inbox, PostgresInventory, ReviewedERP, application, deliver_one
from payment_reconciliation import reconcile_capture
from orders import TAX_REVIEW_ACTIONS, normalize_order
from shipment_reconciliation import reconcile_shipment
from zero_balance_reconciliation import reconcile_zero_balance
from mp_publication import publish

SITE, ERP = 'danks.store', 'https://erp.danks.store'
STAMP = '%Y-%m-%dT%H:%M:%S'


def reviewed_order(config):
    if config.get('enabled') is not True or type(config.get('woo_order_id')) is not int or config['woo_order_id'] <= 0:
        raise ValueError('Enable a single approved numeric Woo order')
    cutoff = datetime.strptime(config['not_before_gmt'], STAMP)
    return str(config['woo_order_id']), cutoff


def admit_order(order, order_id, cutoff):
    return ((order_id is None or str(order['id']) == order_id)
            and order.get('status') not in ('checkout-draft', 'auto-draft')
            and datetime.strptime(order['date_created_gmt'], STAMP) >= cutoff)


def order_scope(config, command, selected=None):
    if config.get('mode', 'pilot') == 'pilot':
        order_id, cutoff = reviewed_order(config)
        if selected is not None and selected != order_id:
            raise ValueError('Cannot select another order in pilot mode')
        return order_id, cutoff
    if config.get('mode') != 'review' or config.get('enabled') is not True:
        raise ValueError('Explicit production review mode required')
    cutoff = datetime.strptime(config['not_before_gmt'], STAMP)
    if command in ('serve', 'operator', 'init', 'queue', 'publish', 'cycle', 'catalog-observed'):
        if selected is not None:
            raise ValueError('This command does not take an order ID')
        return None, cutoff
    if not selected or not re.fullmatch(r'[1-9][0-9]{0,18}', selected) or int(selected) >= 2**63:
        raise ValueError('Select a single numeric Woo order with --order-id')
    return selected, cutoff


def operator_bind(value):
    """Loopback by default. A container bridge needs an explicit private (RFC 1918) address, never a wildcard."""
    import ipaddress
    if not value:
        return '127.0.0.1'
    address = ipaddress.ip_address(value)
    if address.is_unspecified or not (address.is_loopback or address.is_private):
        raise ValueError('Operator API may bind only loopback or an explicit private address')
    return str(address)


def pilot_config(config, *, mp=None, order_id=None):
    revision = None
    retained = None
    if getattr(mp, 'production', False) is True and order_id:
        mp.catalog_config = config
        with mp.connect() as db:
            retained = mp.admitted_snapshot(db, ('woocommerce', SITE, str(order_id)))
    mode = config.get('catalog_mode', 'legacy_24')
    if mode not in SUPPORTED_CATALOG_MODES:
        raise ValueError(f'Unsupported catalog_mode: {mode}')
    if mode == 'dynamic_reviewed':
        if mp is None:
            raise ValueError('MushroomProcess connection required in dynamic_reviewed mode')
        cohort = load_reviewed_cohort(mp, dict(config, min_active_mappings=0) if retained else config, site=config.get('site_key', SITE))
        revision = cohort['cohort_revision']
        mappings, items = merge_order_admission_config(config, cohort)
        if 'catalog_job' in config and not retained:
            active = {key: {field: entry[field] for field in ('sku', 'erp_item_code', 'ecommerce_id')}
                      for key, entry in mappings.items() if entry['enabled']}
            if active != config.get('catalog_active'):
                raise ValueError('Admission mappings differ from the published policy')
        if retained:
            # Scoped to this ledger key. Ingestion verifies the complete original line set.
            mappings = {}
            for line in retained['lines']:
                source = retained['line_sources'][line['line_id']]
                mappings[str(source['variation_id'] or source['product_id'])] = dict(
                    product_id=int(source['product_id']), sku=source['sku'], enabled=True,
                    ecommerce_id=line['ecommerce_id'], erp_item_code=line['erp_item_code'])
            items = [line['erp_item_code'] for line in retained['lines']]
    else:
        if mp is not None:
            validate_legacy_24_rollback(mp, config, site=config.get('site_key', SITE))
        mappings = config['mappings']
        items = config['approved_item_codes']
    if not isinstance(items, list) or not items:
        raise ValueError('Explicit approved production Items required')
    return dict(mappings=mappings, catalog_revision=revision, gateways={'clover_payments': 'clover', '': 'manual_unpaid', 'cod': 'cash'},
                pilot_items=frozenset(items), reviewed_mapping=True, clover_capture_pilot=True, production=True, cash_receipt_pilot=config.get('cash_orders_enabled') is True)


def review_order(inbox, key, config, cutoff, *, mp=None):
    raw, identity = inbox.latest_order_source(key)
    if not admit_order(raw, key[2], cutoff):
        raise ValueError('Receipt predates the approved cutoff')
    event = normalize_order(raw, identity, **pilot_config(config, mp=mp, order_id=key[2]))
    commercial = event['commercial']
    lines = [dict(line_id=row['line_id'], item_code=row['erp_item_code'], quantity=row['quantity'],
                  line_total=commercial['line_totals'][row['line_id']]) for row in event['lines']]
    return dict(order_id=key[2], event_id=event['event_id'], status=event['status'], currency=event['currency'],
                total=event['total'], shipping=commercial['shipping'], tax=commercial['tax'],
                destination_hash=commercial['destination'], lines=lines,
                has_clover_reference=bool(event['processor_payment_id']), refunds=event['refunds'],
                payment_processor=event['payment_processor'],
                commercial_sha256=event.get('commercial_sha256'),
                zero_balance_discount=commercial.get('zero_balance_discount'))


def order_ledger(mp, key):
    with mp.connect() as db:
        row = db.execute("""SELECT o.status, o.reservation_confirmed, o.inventory_committed,
                     l.sales_order, l.sales_invoice, l.payment_entry, o.revision,
                     (SELECT coalesce(sum(r.quantity),0) FROM public.mp_commerce_reservations r
                       WHERE (r.provider,r.site_key,r.external_order_id) =
                             (o.provider,o.site_key,o.external_order_id)),
                     (SELECT count(*) FROM public.mp_commerce_shipped_units p
                       WHERE (p.provider,p.site_key,p.external_order_id) =
                             (o.provider,o.site_key,o.external_order_id))
                FROM public.mp_commerce_orders o LEFT JOIN public.mp_commerce_erp_links l
                 USING (provider,site_key,external_order_id)
                WHERE (o.provider,o.site_key,o.external_order_id)=(%s,%s,%s)""", key).fetchone()
    columns = ('mp_status', 'reservation_confirmed', 'inventory_committed', 'sales_order',
               'sales_invoice', 'payment_entry', 'revision', 'held_units', 'shipped_units')
    return dict(zip(columns, row)) if row else {'mp_status': 'missing'}


def admission_status(receipts, ledger):
    """Surface the earliest unresolved target using only durable, scoped evidence."""
    if not receipts:
        return {'next_step': 'await_authenticated_receipt', 'admission_stage': 'receipt',
                'tax_evidence': 'pending', 'payment_evidence': 'pending',
                'safe_retry_event_id': None, 'fulfillment_prerequisites_verified': False}
    latest = max(enumerate(receipts), key=lambda pair: (pair[1]['revision'], pair[0]))[1]
    pending = next((r for r in receipts if r['state'] in ('pending', 'leased', 'dead')), None)
    current = pending or latest
    error = current['last_error']
    mp_receipt = current['mushroomprocess'] or {}
    retry = (current is latest and current['state'] == 'dead' and current['erp'] is None
             and error != 'routine_exception_review'
             and mp_receipt.get('status') in ('applied', 'duplicate'))
    stage = 'fulfillment'
    failed_target = None
    if current['state'] == 'leased':
        step = 'worker_processing'
        stage = 'delivery'
    elif mp_receipt.get('status') == 'awaiting_checkout_completion':
        step = 'await_completed_checkout'
        stage = 'checkout'
    elif error in DECISION_REVIEW_CODES:
        step = error
        stage = 'operator_decision'
    elif error in TAX_REVIEW_ACTIONS or error in ('tax_review', 'channel_tax_review', 'channel_tax_configuration_review', 'destination_jurisdiction_review', 'promotion_policy_review') or error and (error.startswith('erp_preflight:') or error.endswith(':tax_class')):
        step = error
        stage, failed_target = 'erp_preflight', 'erp'
    elif error == ADMISSION_LIMIT_REVIEW:
        step = error
        stage, failed_target = 'financial_review', 'erp'
        retry = current is latest and current['state'] == 'dead' and current['erp'] is None
    elif not current['mushroomprocess']:
        step = error or 'review_and_admit'
        stage = 'inventory_admission'
        failed_target = 'mushroomprocess' if error else None
    elif not current['erp'] or not ledger.get('sales_order'):
        step = error or 'finish_erp_target'
        stage = 'erp_order'
        failed_target = 'erp' if error else None
    elif ledger.get('mp_status') not in ('processing', 'completed'):
        step = 'review_order_status'
        stage = 'order_status'
    elif current['state'] != 'done' or ledger.get('revision') != latest['revision']:
        step = 'reconcile_delivery_revision'
        stage = 'delivery'
    elif not ledger.get('reservation_confirmed'):
        step = error or 'verify_financial_evidence_and_reservation'
        stage = 'financial_review'
        retry = current is latest and error in FINANCIAL_REVIEW_CODES
    elif not ledger.get('sales_invoice'):
        step = 'verify_invoice_link'
        stage = 'financial_review'
    else:
        step = 'review_fulfillment_workspace'
    tax = 'pending'
    if error in ('tax_review', 'destination_jurisdiction_review') or error and 'tax' in error:
        tax = 'review_required'
    elif (current['erp'] or {}).get('status') == 'staged':
        tax = (current['erp'] or {}).get('tax_evidence', 'erp_order_staged')
    payment = 'pending'
    if ledger.get('reservation_confirmed') and ledger.get('sales_invoice'):
        payment = 'payment_entry_linked' if ledger.get('payment_entry') else 'financial_evidence_linked'
    action = TAX_REVIEW_ACTIONS.get(error)
    if error == ADMISSION_LIMIT_REVIEW:
        action = ('Verify the existing Clover capture and review the order with accounting. '
                  'Confirm the current ERP admission ceiling or document the disposition of the capture.')
    return {'event_id': current['event_id'], 'revision': current['revision'], 'delivery': current['state'],
            **({'review_action': action} if action else {}),
            'next_step': step, 'admission_stage': stage, 'failed_target': failed_target,
            'tax_evidence': tax, 'payment_evidence': payment,
            'financial_attempts': current.get('financial_attempts', 0),
            'financial_next_attempt_at': current.get('financial_next_attempt_at'),
            'safe_retry_event_id': current['event_id'] if retry else None,
            'fulfillment_prerequisites_verified': step == 'review_fulfillment_workspace',
            'ledger': ledger}


def connector(dsn, expected_name):
    import psycopg
    from psycopg.conninfo import conninfo_to_dict
    if not expected_name or conninfo_to_dict(dsn).get('dbname') != expected_name:
        raise ValueError('Explicit reviewed Postgres database identity required')

    def connect():
        db = psycopg.connect(dsn)
        if db.execute('SELECT current_database()').fetchone()[0] != expected_name:
            db.close()
            raise ValueError('Postgres database identity drift')
        return db
    return connect


def cycle(inbox, mp, config):
    """Keep later receipts moving after an order's private quote/ERP review."""
    if config.get('mode') != 'review' or config.get('automation_enabled') is not True:
        raise ValueError('Enable the reviewed multi-order cycle explicitly')
    if config.get('routine_order_policy', {}).get('enabled') is True:
        return routine_cycle(inbox, mp, config)
    directory = Path(config['quote_directory'])
    if not directory.is_dir() or directory.stat().st_mode & 0o077:
        raise ValueError('Private reviewed quote directory required')
    base_policy = config['draft_policy']
    if base_policy.get('allow_zero_tax_fixture'):
        raise ValueError('Production requires reviewed tax quotes')
    clover = None
    if config.get('automatic_capture') is True:
        clover = CloverSandboxEvidence(site_key=SITE, merchant_id=os.environ['CLOVER_LIVE_MERCHANT_ID'],
                  private_key=os.environ['CLOVER_LIVE_PRIVATE_KEY'], enabled=True, production=True,
                  platform_token=os.environ.get('CLOVER_LIVE_PLATFORM_TOKEN'))
    outcomes = []
    for path in sorted(directory.glob('*.json')):
        order_id = path.stem
        order_scope(config, 'work-once', order_id)
        if path.stat().st_mode & 0o077:
            raise ValueError('Private reviewed quote required')
        quote = json.loads(path.read_text())
        if quote.get('source_order') != order_id:
            raise ValueError('Reviewed quote differs from its numeric filename')
        policy = dict(base_policy, tax_quotes={**base_policy.get('tax_quotes', {}), order_id: quote})
        erp = ReviewedERP(ERP, os.environ['ERP_AUTHORIZATION'], {}, request_erp_customer,
                          mapping_policy=policy, production=True)
        worked = deliver_one(inbox, mp, erp, site=SITE, order_id=order_id,
                             pilot_configs={SITE: pilot_config(config, mp=mp, order_id=order_id)})
        outcome = dict(order_id=order_id, worked=worked)
        if clover is not None:
            try:
                key = ('woocommerce', SITE, order_id)
                event, _ = inbox.completed_woo_payment_source(key)
                if event.get('payment_processor') == 'cash':
                    outcome['capture'] = 'separate_cash_receipt_required'
                elif event.get('payment_processor') == 'no_payment_required':
                    outcome['capture'] = 'separate_zero_balance_review_required'
                elif event.get('refunds'):
                    outcome['capture'] = 'refund_review'
                elif event['status'] in ('processing', 'completed') and not order_ledger(mp, key).get('reservation_confirmed'):
                    posting_date = config.get('capture_posting_dates', {}).get(order_id)
                    if posting_date is None:
                        outcome['capture'] = 'posting_date_review'
                    else:
                        outcome['capture'] = reconcile_capture(inbox, mp, erp, clover, key,
                            posting_date, os.environ['COMMERCE_CAPTURE_EVIDENCE_KEY'],
                            production=True)['status']
            except Exception:
                outcome['capture'] = 'capture_review'
        outcomes.append(outcome)
    if config.get('cash_accounting_config'):
        from cash_reconciliation import cycle as cash_cycle
        outcomes.append({'cash_receipts': cash_cycle(config['cash_accounting_config'])})
    return outcomes



def routine_cycle(inbox, mp, config):
    """Drive the existing intake and payment paths for a bounded reviewed cohort."""
    finance = config['routine_order_policy']
    tax = config['channel_tax_policy']
    gift_only = finance.get('gift_only') is True
    if (finance.get('version') != 1 or not finance.get('policy_id')
            or finance.get('tax_policy_id') != tax.get('policy_id') or tax.get('enabled') is not True
            or (config.get('automatic_capture') is True) == gift_only
            or (tax.get('gift_only') is True) != gift_only
            or finance.get('posting_date_basis') != 'same_utc_checkout_and_paid_day'
            or config.get('cash_accounting_config')
            or gift_only and (not finance.get('gift_coupon_code')
                              or finance['gift_coupon_code'] not in tax.get('approved_coupons', []))):
        raise ValueError('Explicit checkout tax and routine financial policy required')
    if tax.get('prepayment_required') is True and len(os.environ.get('COMMERCE_CHECKOUT_TAX_EVIDENCE_KEY', '')) < 32:
        raise ValueError('Pre-payment verification key is unavailable')
    _, cutoff = order_scope(config, 'cycle')
    policies = dict(config['draft_policy'], routine=True, gift_only=gift_only)
    if policies.get('allow_zero_tax_fixture'):
        raise ValueError('Routine production admission requires channel tax evidence')
    erp = ReviewedERP(ERP, os.environ['ERP_AUTHORIZATION'], {}, request_erp_customer,
                      mapping_policy=policies, production=True)
    if not gift_only:
        clover = CloverSandboxEvidence(
            site_key=SITE, merchant_id=os.environ['CLOVER_LIVE_MERCHANT_ID'],
            private_key=os.environ['CLOVER_LIVE_PRIVATE_KEY'], enabled=True, production=True,
            platform_token=os.environ.get('CLOVER_LIVE_PLATFORM_TOKEN'),
        )
        if clover.merchant != finance.get('merchant_id'):
            raise ValueError('Clover merchant differs from routine financial policy')
        secret = os.environ['COMMERCE_CAPTURE_EVIDENCE_KEY']
    outcomes = []
    proof_required = tax.get('prepayment_required') is True
    deadline = monotonic() + 60
    for order_id in inbox.routine_order_ids(SITE, cutoff.isoformat() + '+00:00', due_only=proof_required):
        if proof_required and monotonic() >= deadline:
            break
        key = ('woocommerce', SITE, order_id)
        raw, identity = inbox.latest_order_source(key)
        if not admit_order(raw, order_id, cutoff):
            continue
        if gift_only and [row.get('code') for row in (raw.get('coupon_lines') or [])] != [finance['gift_coupon_code']]:
            continue
        ledger = order_ledger(mp, key)
        approved = None
        operator_decision = None
        if hasattr(inbox, 'approved_decision'):
            approved = inbox.approved_decision(key, identity['revision'], identity['event_id'])
            if approved and approved.get('treatment'):
                operator_decision = sign_decision_attestation(
                    approved, os.environ.get('COMMERCE_CHANNEL_TAX_EVIDENCE_KEY', ''),
                )
                if approved.get('outcome') == 'pending' and hasattr(inbox, 'note_decision_outcome'):
                    inbox.note_decision_outcome(approved['decision_id'], outcome='processing')
        # Ingest later lifecycle receipts even when the reservation already exists.
        config_for_order = pilot_config(config, mp=mp, order_id=order_id)
        config_for_order['channel_tax_policy'] = tax
        if config.get('guided_decisions'):
            config_for_order['guided_config'] = config
        if operator_decision is not None:
            config_for_order['operator_decision'] = operator_decision
        if proof_required:
            config_for_order['channel_tax_policy_history'] = config.get('channel_tax_policy_history')
        worked = deliver_one(inbox, mp, erp, site=SITE, order_id=order_id,
                             lease_seconds=240 if proof_required else 60,
                             pilot_configs={SITE: config_for_order})
        outcome = dict(order_id=order_id, worked=worked)
        outcomes.append(outcome)
        if ledger.get('reservation_confirmed') and not proof_required:
            continue
        try:
            event, _ = inbox.completed_woo_payment_source(key)
        except ValueError:
            continue
        if (event.get('payment_processor') not in ('clover', 'no_payment_required') or event.get('refunds')
                or event['status'] not in ('processing', 'completed')
                or 'channel_tax_evidence' not in event
                or gift_only and event['payment_processor'] != 'no_payment_required'):
            continue
        if ledger.get('reservation_confirmed') and ledger.get('sales_invoice'):
            if ledger.get('revision') == event['revision']:
                inbox.note_confirmed_ledger(key, event['event_id'])
                if approved and hasattr(inbox, 'note_decision_outcome'):
                    inbox.note_decision_outcome(
                        approved['decision_id'], outcome='completed',
                        detail={
                            'sales_order': ledger.get('sales_order'),
                            'sales_invoice': ledger.get('sales_invoice'),
                            'payment_entry': ledger.get('payment_entry'),
                            'reservation_confirmed': True,
                        },
                    )
            continue
        claim = inbox.claim_routine_finance(key, event['event_id'])
        if claim is None:
            continue
        try:
            if event['payment_processor'] == 'no_payment_required':
                finance_result = reconcile_zero_balance(
                    inbox, mp, erp, key, production=True,
                    routine_policy_id=finance['policy_id'],
                    operator_decision=operator_decision,
                )
                outcome['capture'] = finance_result['status']
            elif not gift_only:
                paid_at = datetime.strptime(event['channel_tax_evidence']['paid_at_gmt'], STAMP)
                checkout = event['commercial']['order_date']
                if paid_at.date().isoformat() != checkout:
                    raise ValueError('Posting date requires reconciliation')
                finance_result = reconcile_capture(
                    inbox, mp, erp, clover, key, checkout, secret,
                    production=True, routine_policy_id=finance['policy_id'],
                )
                outcome['capture'] = finance_result['status']
        except (ERPRequestError, CloverUnavailable) as error:
            outcome['capture'] = inbox.note_routine_financial_result(
                key, event['event_id'], claim, retryable=error.retryable)
            if approved and not error.retryable and hasattr(inbox, 'note_decision_outcome'):
                inbox.note_decision_outcome(
                    approved['decision_id'], outcome='failed',
                    detail={'error': outcome['capture']},
                )
        except (KeyError, TypeError, ValueError, RuntimeError):
            outcome['capture'] = inbox.note_routine_financial_result(
                key, event['event_id'], claim, retryable=False)
            if approved and hasattr(inbox, 'note_decision_outcome'):
                inbox.note_decision_outcome(
                    approved['decision_id'], outcome='failed',
                    detail={'error': outcome['capture']},
                )
        else:
            inbox.note_routine_financial_result(key, event['event_id'], claim)
            if approved and hasattr(inbox, 'note_decision_outcome'):
                inbox.note_decision_outcome(
                    approved['decision_id'], outcome='completed',
                    detail={
                        'sales_order': finance_result.get('sales_order'),
                        'sales_invoice': finance_result.get('sales_invoice'),
                        'payment_entry': finance_result.get('payment_entry'),
                        'reservation_confirmed': True,
                    },
                )
    return outcomes


def _load_operator_actor_tokens():
    tokens = {}
    path_str = os.environ.get('COMMERCE_ORDER_ACTOR_TOKENS_FILE', '').strip()
    if not path_str:
        cred_dir = os.environ.get('CREDENTIALS_DIRECTORY', '').strip()
        if cred_dir:
            candidate = Path(cred_dir) / 'commerce-operator-actors.json'
            if candidate.exists():
                path_str = str(candidate)
    if path_str:
        from private_config import read_private_json
        data = read_private_json(Path(path_str), expected_credential_names={'commerce-operator-actors.json'})
        if not isinstance(data, dict):
            raise ValueError('Actor tokens file must be a JSON object mapping tokens to verified emails')
        tokens.update(data)
    # Explicit interim shared authorized principal (distinct server-side decision token
    # without browser-supplied actor claims; used when trusted identity proxy is not yet active).
    decision_token = os.environ.get('COMMERCE_ORDER_DECISION_TOKEN', '').strip()
    decision_principal = os.environ.get('COMMERCE_ORDER_DECISION_PRINCIPAL', '').strip()
    signing_key = os.environ.get('COMMERCE_OPERATOR_IDENTITY_KEY', '').strip()
    if decision_principal and not signing_key:
        if not decision_token:
            raise ValueError('COMMERCE_ORDER_DECISION_TOKEN is required when COMMERCE_ORDER_DECISION_PRINCIPAL is set')
        tokens[decision_token] = decision_principal
    return tokens or None


def _proxy_decision_token():
    if os.environ.get('COMMERCE_ORDER_DECISION_PRINCIPAL', '').strip() and not os.environ.get('COMMERCE_OPERATOR_IDENTITY_KEY', '').strip():
        return None
    return os.environ.get('COMMERCE_ORDER_DECISION_TOKEN') or None


def _file_stamp(path):
    st = path.stat()
    return (st.st_mtime_ns, st.st_ino, st.st_size)


def _merge_operator_catalog_runtime(base_config, runtime_config):
    if not isinstance(runtime_config, dict):
        raise ValueError('Operator catalog runtime must be a JSON object')
    merged = dict(base_config)
    runtime_policy = runtime_config.get('channel_tax_policy')
    if runtime_policy is not None:
        if not isinstance(runtime_policy, dict):
            raise ValueError('Operator catalog runtime channel_tax_policy must be an object')
        base_site = base_config.get('site_key') or (base_config.get('channel_tax_policy') or {}).get('site_key')
        if base_site and runtime_policy.get('site_key') and runtime_policy['site_key'] != base_site:
            raise ValueError('Operator catalog runtime site_key differs from enrolled store')
        base_merchant = (base_config.get('channel_tax_policy') or {}).get('merchant_id')
        if base_merchant and runtime_policy.get('merchant_id') and runtime_policy['merchant_id'] != base_merchant:
            raise ValueError('Operator catalog runtime merchant_id differs from enrolled store')
        merged['channel_tax_policy'] = runtime_policy
    if 'channel_tax_policy_history' in runtime_config:
        merged['channel_tax_policy_history'] = runtime_config['channel_tax_policy_history']
    if 'catalog_job' in runtime_config:
        merged['catalog_job'] = runtime_config['catalog_job']
    if 'catalog_active' in runtime_config:
        merged['catalog_active'] = runtime_config['catalog_active']
    if isinstance(runtime_config.get('mappings'), dict):
        merged['mappings'] = runtime_config['mappings']
    elif isinstance(runtime_config.get('catalog_active'), dict):
        merged['mappings'] = {
            k: {**v, 'enabled': v.get('enabled', True)} if isinstance(v, dict) else v
            for k, v in runtime_config['catalog_active'].items()
        }
    return merged


def operator_config_loader(base_config, config_path=None, environment=None):
    """Return a per-request config loader that reloads channel_tax_policy when files change."""
    from private_config import read_private_json

    env = os.environ if environment is None else environment
    cfg_path = Path(config_path) if config_path is not None else None
    raw_runtime = (env.get('COMMERCE_OPERATOR_CATALOG_RUNTIME') or '').strip()
    runtime_path = Path(raw_runtime) if raw_runtime else None
    if runtime_path is not None and not runtime_path.is_absolute():
        raise ValueError('COMMERCE_OPERATOR_CATALOG_RUNTIME must use an absolute path')

    state = {
        'base': dict(base_config),
        'cfg_stamp': _file_stamp(cfg_path) if cfg_path is not None and cfg_path.exists() else None,
        'runtime': None,
        'runtime_stamp': None,
        'effective': None,
    }

    if runtime_path is not None:
        state['runtime'] = read_private_json(runtime_path)
        state['runtime_stamp'] = _file_stamp(runtime_path)
        state['effective'] = _merge_operator_catalog_runtime(state['base'], state['runtime'])
    else:
        state['effective'] = _merge_operator_catalog_runtime(state['base'], state['base']) if 'catalog_active' in state['base'] else state['base']

    def load():
        changed = False
        if cfg_path is not None:
            stamp = _file_stamp(cfg_path)
            if stamp != state['cfg_stamp']:
                state['base'] = read_private_json(cfg_path, expected_credential_names={'commerce-order.json'})
                state['cfg_stamp'] = stamp
                changed = True
        if runtime_path is not None:
            stamp = _file_stamp(runtime_path)
            if stamp != state['runtime_stamp']:
                state['runtime'] = read_private_json(runtime_path)
                state['runtime_stamp'] = stamp
                changed = True
            if changed:
                state['effective'] = _merge_operator_catalog_runtime(state['base'], state['runtime'])
        elif changed:
            state['effective'] = (
                _merge_operator_catalog_runtime(state['base'], state['base'])
                if 'catalog_active' in state['base']
                else state['base']
            )
        return state['effective']

    return load


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=('init', 'serve', 'status', 'queue', 'review', 'ledger', 'admission-status', 'work-once', 'capture', 'shipment', 'zero-balance', 'replay', 'publish', 'cycle', 'operator', 'catalog-observed'))
    parser.add_argument('--config', required=True, type=Path)
    parser.add_argument('--port', type=int)
    parser.add_argument('--order-id')
    parser.add_argument('--charge-id')
    parser.add_argument('--tax-quote', type=Path)
    parser.add_argument('--posting-date')
    parser.add_argument('--event-id')
    parser.add_argument('--movement-reference')
    args = parser.parse_args()
    if os.environ.get('COMMERCE_PRODUCTION_ORDER_PILOT') != '1':
        parser.error('Explicit production opt-in and private config required')
    try:
        from private_config import read_private_json
        config = read_private_json(args.config, expected_credential_names={'commerce-order.json'})
    except (OSError, ValueError):
        parser.error('Explicit production opt-in and private config required')
    if config.get('catalog_mode', 'legacy_24') not in SUPPORTED_CATALOG_MODES:
        parser.error('Unsupported catalog_mode')
    if args.event_id and (args.command not in ('replay', 'work-once')
                          or not re.fullmatch(r'[a-f0-9]{64}', args.event_id)):
        parser.error('Choose an exact authenticated receipt digest for replay or recovery')
    order_id, cutoff = order_scope(config, args.command, args.order_id)
    key = ('woocommerce', SITE, order_id)
    if config['inbox_database'] == config['mp_database']:
        parser.error('Use a dedicated order inbox database')
    connect_inbox = connector(os.environ['COMMERCE_LIVE_INBOX_DSN'], config['inbox_database'])
    inbox = Inbox(connect_inbox)
    command = args.command
    if command == 'init':
        with connect_inbox() as db:
            db.execute(Path(__file__).with_name('inbox.sql').read_text())
        return
    if command == 'queue':
        print(json.dumps(inbox.order_queue(*key[:2]), default=str))
        return
    if command == 'review':
        mode = config.get('catalog_mode', 'legacy_24')
        if mode not in SUPPORTED_CATALOG_MODES:
            parser.error(f'Unsupported catalog_mode: {mode}')
        review_mp = None
        if mode == 'dynamic_reviewed':
            dsn = os.environ.get('COMMERCE_LIVE_MP_DSN', '').strip()
            if not dsn:
                parser.error('COMMERCE_LIVE_MP_DSN required for review in dynamic_reviewed mode')
            review_mp = PostgresInventory(connector(dsn, config['mp_database']),
                                          erp_site='erp.danks.store', production=True)
        elif os.environ.get('COMMERCE_LIVE_MP_DSN', '').strip():
            review_mp = PostgresInventory(connector(os.environ['COMMERCE_LIVE_MP_DSN'], config['mp_database']),
                                          erp_site='erp.danks.store', production=True)
        print(json.dumps(review_order(inbox, key, config, cutoff, mp=review_mp)))
        return
    if command == 'status':
        print(json.dumps(inbox.order_status(key), default=str))
        return
    if command == 'replay':
        if not args.event_id or not any(row['event_id'] == args.event_id
                                       for row in inbox.order_status(key)):
            parser.error('Receipt is outside the approved production order')
        inbox.replay((key[0], key[1], args.event_id))
        return
    if command == 'serve':
        secret = os.environ['COMMERCE_LIVE_WEBHOOK_SECRET']
        if len(secret) < 32:
            parser.error('Dedicated production webhook secret required')
        route = dict(unpaid_pilot=True, secrets=[secret],
                     admit=lambda order: admit_order(order, order_id, cutoff))
        handler = application(inbox, {SITE: route})
        if config.get('operator_admission_enabled') is True:
            from operator_admission import mount_operator_admission
            reader = PostgresInventory(connector(os.environ['COMMERCE_LIVE_MP_DSN'], config['mp_database']),
                                       erp_site='erp.danks.store', production=True)
            handler = mount_operator_admission(handler, inbox, reader, SITE,
                                               os.environ['COMMERCE_ORDER_OPERATOR_TOKEN'],
                                               admission_status, order_ledger, erp_origin=ERP,
                                               config=operator_config_loader(config, args.config, os.environ),
                                               decision_token=_proxy_decision_token(),
                                               actor_tokens=_load_operator_actor_tokens(),
                                               identity_signing_key=os.environ.get('COMMERCE_OPERATOR_IDENTITY_KEY'))
        with make_server('127.0.0.1', args.port or 8102, handler) as server:
            server.serve_forever()
        return
    if command == 'operator':
        # Separate capability from webhook receipt: status and exact-receipt requeue only.
        # No webhook secret, ERP posting credential or payment credential is loaded here.
        from operator_admission import mount_operator_admission

        def not_found(environ, start_response):
            start_response('404 Not Found', [('Content-Type', 'text/plain'), ('Content-Length', '0')])
            return [b'']

        reader = PostgresInventory(connector(os.environ['COMMERCE_LIVE_MP_DSN'], config['mp_database']),
                                   erp_site='erp.danks.store', production=True)
        handler = mount_operator_admission(not_found, inbox, reader, SITE,
                                           os.environ['COMMERCE_ORDER_OPERATOR_TOKEN'],
                                           admission_status, order_ledger, erp_origin=ERP,
                                           config=operator_config_loader(config, args.config, os.environ),
                                           decision_token=_proxy_decision_token(),
                                           actor_tokens=_load_operator_actor_tokens(),
                                           identity_signing_key=os.environ.get('COMMERCE_OPERATOR_IDENTITY_KEY'))
        with make_server(operator_bind(os.environ.get('COMMERCE_OPERATOR_BIND')), args.port or 8103, handler) as server:
            server.serve_forever()
        return
    mp = PostgresInventory(connector(os.environ['COMMERCE_LIVE_MP_DSN'], config['mp_database']),
                           erp_site='erp.danks.store', production=True)
    if command == 'catalog-observed':
        from destination_jurisdiction import policy_digest
        if config.get('catalog_mode') != 'dynamic_reviewed':
            parser.error('Reviewed dynamic mappings required')
        pilot_config(config, mp=mp)
        print(json.dumps(dict(catalog_job=config['catalog_job'], catalog_active=config['catalog_active'],
                              policy_sha256=policy_digest(config['channel_tax_policy']))))
        return
    if command == 'admission-status':
        receipts = inbox.order_status(key)
        mp_ledger = order_ledger(mp, key)
        raw_order, _, payload = inbox.latest_order_context(key)
        decisions = inbox.order_decisions(key)
        status = evaluate_admission(
            admission_status(receipts, mp_ledger),
            receipts=receipts, ledger=mp_ledger, raw_order=raw_order, payload=payload,
            config=config, decisions=decisions, site=SITE, order_id=order_id,
        )
        print(json.dumps(status, default=str))
        return
    if command == 'ledger':
        print(json.dumps(order_ledger(mp, key), default=str))
        return
    if command == 'cycle':
        result = {'orders': cycle(inbox, mp, config)}
        if config.get('publication_enabled') is True:
            erp = ReviewedERP(ERP, os.environ['ERP_AUTHORIZATION'], {}, request_erp_customer, production=True)
            result['publication'] = publish(mp, erp, config)
        print(json.dumps(result))
        return
    if command == 'publish':
        if config.get('publication_enabled') is not True:
            parser.error('Explicit MP publication opt-in required')
        erp = ReviewedERP(ERP, os.environ['ERP_AUTHORIZATION'], {}, request_erp_customer, production=True)
        print(json.dumps(publish(mp, erp, config)))
        return
    policy = config['draft_policy']
    if args.tax_quote is not None:
        if command != 'work-once' or args.tax_quote.stat().st_mode & 0o077:
            parser.error('Use a private quote file only for work-once')
        quote = json.loads(args.tax_quote.read_text())
        if not isinstance(quote, dict) or quote.get('source_order') != order_id:
            parser.error('Quote does not belong to the selected Woo order')
        policy = dict(policy, tax_quotes={**policy.get('tax_quotes', {}), order_id: quote})
    if policy.get('allow_zero_tax_fixture'):
        parser.error('Use a reviewed production destination tax quote')
    erp = ReviewedERP(ERP, os.environ['ERP_AUTHORIZATION'], {}, request_erp_customer,
                      mapping_policy=policy, production=True)
    if command == 'work-once':
        row = pilot_config(config, mp=mp, order_id=order_id)
        if args.tax_quote is None and config.get('channel_tax_policy', {}).get('enabled') is True:
            row['channel_tax_policy'] = config['channel_tax_policy']
        print(json.dumps({'worked': deliver_one(inbox, mp, erp, site=SITE, order_id=order_id,
                                               pilot_configs={SITE: row}, event_id=args.event_id),
                          'receipts': inbox.order_status(key)}))
    elif command == 'zero-balance':
        print(json.dumps(reconcile_zero_balance(inbox, mp, erp, key, production=True)))
    elif command == 'capture':
        charge = args.charge_id if config.get('mode') == 'review' else config.get('clover_charge_id')
        if not args.posting_date or not charge:
            parser.error('Review the exact Clover charge ID and posting date')
        event, _ = inbox.completed_woo_payment_source(key)
        if event.get('processor_payment_id') != charge:
            parser.error('Woo receipt differs from the approved Clover charge')
        clover = CloverSandboxEvidence(site_key=SITE, merchant_id=os.environ['CLOVER_LIVE_MERCHANT_ID'],
                    private_key=os.environ['CLOVER_LIVE_PRIVATE_KEY'], enabled=True, production=True,
                  platform_token=os.environ.get('CLOVER_LIVE_PLATFORM_TOKEN'))
        print(json.dumps(reconcile_capture(inbox, mp, erp, clover, key, args.posting_date,
                         os.environ['COMMERCE_CAPTURE_EVIDENCE_KEY'], production=True)))
    else:
        if not args.movement_reference:
            parser.error('--movement-reference required')
        print(json.dumps(reconcile_shipment(mp, erp, key, args.movement_reference,
                         os.environ['COMMERCE_SHIPMENT_EVIDENCE_KEY'], production=True)))


if __name__ == '__main__':
    main()
