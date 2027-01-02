"""Read a verified card capture and converge ERP and MP using durable identities."""
from datetime import date
import hmac
import json
from urllib.parse import urlsplit

from staging_origin import order_pair


def post_and_verify(erp, module, write_method, read_method, packet, *, routine):
    def request(method, body):
        endpoint = f'/api/method/rootedops_commerce.{module}.{method}'
        return erp.request(erp.base + endpoint, erp.authorization, 'POST', body)['message']

    if routine:
        # Read by durable financial identity before posting. A lost response
        # after ERP commit converges through the read and inventory link only.
        previous = request(read_method, dict(packet, allow_missing=True))
        if previous != {'status': 'not_posted'}:
            if not isinstance(previous, dict) or not previous.get('sales_invoice'):
                raise ValueError('Invalid independent ERP financial readback')
            return previous
    result = request(write_method, packet)
    if routine and request(read_method, packet) != result:
        raise ValueError('Independent ERP financial readback differs')
    return result


def require_matchable(inventory, packet):
    """Ask the order ledger for its answer and undo it. ERPNext posts first, so a later refusal would be half a record."""
    with inventory.connect() as db:
        try:
            db.execute('SELECT public.mp_commerce_match_payment(%s::jsonb)', (json.dumps(packet),))
        except Exception as error:
            if getattr(error, 'sqlstate', None) == 'P0001':  # RAISE EXCEPTION: a decision, not an outage
                raise ValueError('The order ledger refuses this payment; nothing was posted') from None
            raise
        finally:
            db.rollback()


def reconcile_capture(inbox, inventory, erp, processor, key, posting_date, secret, *, production=False, routine_policy_id=None):
    provider, site, order_id = key
    order_pair(erp.base, 'https://' + site, production=production, destination=getattr(erp, 'destination', None))
    if provider != 'woocommerce' or not isinstance(secret, str) or len(secret) < 32:
        raise ValueError('Staging Woo identity and private evidence key required')
    event, number = inbox.completed_woo_payment_source(key)
    if event.get('payment_processor') == 'no_payment_required':
        raise ValueError('Zero-balance orders require separate ERP evidence')
    if event.get('refunds'):
        processor.evidence(event, reviewed_order={'id': order_id, 'number': number})
        return {'status': 'refund_review'}
    if event['status'] not in ('processing', 'completed'):
        return {'status': 'awaiting_paid_woo_snapshot'}
    evidence = processor.evidence(event, reviewed_order={'id': order_id, 'number': number})
    packet = dict(evidence, provider=provider, posting_date=date.fromisoformat(posting_date).isoformat())
    if routine_policy_id is not None:
        checkout = event['channel_tax_evidence']
        packet.update(routine_policy_id=routine_policy_id, source_revision=event['revision'],
                      channel_quote_id=checkout['quote_id'])
    if event.get('payment_processor', 'clover') != 'clover':
        require_matchable(inventory, packet)
    signature = hmac.digest(secret.encode(), json.dumps(packet, sort_keys=True,
                            separators=(',', ':')).encode(), 'sha256').hex()
    result = post_and_verify(erp, 'clover_payment', 'reconcile_capture', 'read_routine_capture',
                             {'payload': json.dumps(packet), 'signature': signature},
                             routine=routine_policy_id is not None)
    with inventory.connect() as db:
        db.execute('SELECT public.mp_commerce_match_payment(%s::jsonb)', (json.dumps(packet),))
        link = dict(provider=provider, site_key=site, external_order_id=order_id,
                    erp_site=urlsplit(erp.base).hostname, **result)
        db.execute('SELECT public.mp_commerce_link_erp(%s::jsonb)', (json.dumps(link),))
        db.execute('SELECT public.mp_commerce_confirm_reservation(%s,%s,%s)', key)
    return {'status': 'confirmed', **result}
