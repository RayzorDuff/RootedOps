"""Converge reviewed ERP evidence and the existing MushroomProcess reservation."""
import json

from staging_origin import order_pair


def reconcile_zero_balance(inbox, inventory, erp, key, *, production=False, routine_policy_id=None):
    order_pair(erp.base, 'https://' + key[1], production=production)
    event = inbox.completed_order(key)
    if (event.get('payment_processor') != 'no_payment_required'
            or event['status'] not in ('processing', 'completed')):
        raise ValueError('Active Woo zero-balance checkout required')
    if routine_policy_id is not None:
        event = dict(event, routine_policy_id=routine_policy_id)
    result = erp.request(erp.base + '/api/method/rootedops_commerce.zero_balance.attach',
                         erp.authorization, 'POST', {'payload': json.dumps(event)})['message']
    if (result['classification'] != 'verified_no_payment_required'
            or result['commercial_sha256'] != event['commercial_sha256']):
        raise ValueError('ERP zero-balance evidence differs from the Woo snapshot')
    if routine_policy_id is not None:
        readback = erp.request(erp.base + '/api/method/rootedops_commerce.zero_balance.read_routine_zero_balance',
                               erp.authorization, 'POST', {'payload': json.dumps(event)})['message']
        if readback != result:
            raise ValueError('Independent ERP zero-balance readback differs')
    packet = dict(result, provider=key[0], site_key=key[1], external_order_id=key[2],
                  erp_site=inventory.erp_site, revision=event['revision'])
    with inventory.connect() as db:
        db.execute('SELECT public.mp_commerce_confirm_zero_balance(%s::jsonb)', (json.dumps(packet),))
    return {'status': 'confirmed', **result}
