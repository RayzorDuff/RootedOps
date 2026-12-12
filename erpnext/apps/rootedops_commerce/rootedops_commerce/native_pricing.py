"""Represent authenticated Woo amounts through ERPNext's native selling fields."""

from decimal import Decimal
from rootedops_commerce.tax_contract import _money


class CommercePricingError(ValueError):
    """A native commercial calculation differed from authenticated evidence."""


def item_rows(values, event):
    commercial = event['commercial']
    if event.get('payment_processor') == 'no_payment_required':
        subtotals = commercial['zero_balance_discount']['line_subtotals']
    else:
        subtotals = commercial.get('line_subtotals')
    if subtotals is None:
        # Older materialized positive orders don't carry gross line evidence.
        if any(not _money(row['rate']) for row in values['items']):
            raise ValueError('Signed merchandise subtotal required for zero rates')
        return None
    lines = event['lines']
    if set(subtotals) != {line['line_id'] for line in lines}:
        raise ValueError('Signed subtotal identities differ')
    rows = []
    for line in lines:
        gross = _money(subtotals[line['line_id']])
        net = _money(commercial['line_totals'][line['line_id']])
        qty = line['quantity']
        if type(qty) is not int or qty <= 0 or gross < net:
            raise ValueError('Invalid signed merchandise allocation')
        gross_unit, gross_extra = divmod(int(gross * 100), qty)
        net_unit, net_extra = divmod(int(net * 100), qty)
        # Allocate the remainder cents to the same first units of each line.
        # At most three rows are needed regardless of the physical quantity.
        start = 0
        for stop in sorted({gross_extra, net_extra, qty} - {0}):
            basis = Decimal(gross_unit + (start < gross_extra)).scaleb(-2)
            rate = Decimal(net_unit + (start < net_extra)).scaleb(-2)
            rows.append(dict(item_code=line['erp_item_code'], qty=stop - start,
                             price_list_rate=str(basis), rate=str(rate),
                             discount_amount=str(basis - rate),
                             discount_percentage=100 if not rate else 0))
            start = stop
    shipping = _money(commercial['shipping'])
    if shipping:
        merchandise = {row['item_code'] for row in rows}
        shipping_row, = [row for row in values['items'] if row['item_code'] not in merchandise]
        rows.append(dict(shipping_row, price_list_rate=str(shipping), discount_amount='0.00'))
    return rows


def check_order(order, values, event, rows):
    if Decimal(str(order.grand_total)) != Decimal(event['total']):
        raise CommercePricingError('ERP calculated total mismatch')
    if rows is None:
        return
    if order.currency != event['currency'] or len(order.items) != len(rows):
        raise CommercePricingError('ERP calculated currency or line count mismatch')
    for native, expected in zip(order.items, rows):
        qty = Decimal(str(expected['qty']))
        net = _money(expected['rate']) * qty
        if (native.item_code != expected['item_code'] or native.is_free_item
                or Decimal(str(native.qty)) != qty
                or _money(native.price_list_rate) != _money(expected['price_list_rate'])
                or _money(native.discount_amount) != _money(expected['discount_amount'])
                or _money(native.rate) != _money(expected['rate'])
                or _money(native.amount) != net or _money(native.net_amount) != net):
            raise CommercePricingError('ERP calculated merchandise line mismatch')
    if _money(order.net_total) != sum(_money(row['rate']) * row['qty'] for row in rows):
        raise CommercePricingError('ERP calculated net mismatch')
    actual_taxes = [(row.charge_type, row.account_head, _money(row.tax_amount)) for row in order.taxes]
    expected_taxes = [(row['charge_type'], row['account_head'], _money(row['tax_amount']))
                      for row in values.get('taxes', [])]
    if actual_taxes != expected_taxes:
        raise CommercePricingError('ERP calculated tax rows mismatch')
