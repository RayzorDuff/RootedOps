"""Converge reviewed ERP evidence and the existing MushroomProcess reservation."""
import json

from payment_reconciliation import post_and_verify
from staging_origin import order_pair


def reconcile_zero_balance(inbox, inventory, erp, key, *, production=False, routine_policy_id=None,
                           operator_decision=None):
    order_pair(erp.base, 'https://' + key[1], production=production, destination=getattr(erp, 'destination', None))
    event = inbox.completed_order(key)
    if (event.get('payment_processor') != 'no_payment_required'
            or event['status'] not in ('processing', 'completed')):
        raise ValueError('Active Woo zero-balance checkout required')
    if routine_policy_id is not None:
        event = dict(event, routine_policy_id=routine_policy_id)
    if operator_decision is not None:
        event = dict(event, operator_decision=operator_decision)
    result = post_and_verify(erp, 'zero_balance', 'attach', 'read_routine_zero_balance',
                             {'payload': json.dumps(event)}, routine=routine_policy_id is not None)
    if (result['classification'] != 'verified_no_payment_required'
            or result['commercial_sha256'] != event['commercial_sha256']):
        raise ValueError('ERP zero-balance evidence differs from the Woo snapshot')
    packet = dict(result, provider=key[0], site_key=key[1], external_order_id=key[2],
                  erp_site=inventory.erp_site, revision=event['revision'])
    with inventory.connect() as db:
        db.execute('SELECT public.mp_commerce_confirm_zero_balance(%s::jsonb)', (json.dumps(packet),))
    return {'status': 'confirmed', **result}
