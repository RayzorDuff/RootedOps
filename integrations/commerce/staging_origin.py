"""Exact HTTPS origins for the authorized commerce staging environments."""
from urllib.parse import urlsplit


def staging_origin(value, service):
    if service not in ('erp', 'shop'):
        raise ValueError('Unknown staging service')
    p = urlsplit(value)
    allowed = {service+'-'+suffix+'.danks.store' for suffix in ('test', 'test2')}
    allowed |= {service+'-'+suffix+'.dankmushrooms.net' for suffix in ('test','test2','test3')}
    if (p.scheme != 'https' or p.hostname not in allowed or p.port not in (None, 443)
            or p.username or p.password or p.query or p.fragment or p.path not in ('', '/')):
        raise ValueError('Exact approved HTTPS staging origin required')
    return 'https://'+p.hostname


def staging_pair(erp, shop):
    erp, shop = staging_origin(erp, 'erp'), staging_origin(shop, 'shop')
    if erp.removeprefix('https://erp-') != shop.removeprefix('https://shop-'):
        raise ValueError('Mixed staging environments refused')
    return erp, shop


def customer_pair(erp, shop, production_erp_pilot=False):
    if production_erp_pilot is True:
        if erp != 'https://erp.danks.store' or shop not in ('https://shop-test.danks.store', 'https://danks.store', 'https://dankmushrooms.net'):
            raise ValueError('Production ERP customer pilot requires the exact shared-Linode pair')
        return erp, shop
    return staging_pair(erp, shop)


def order_pair(erp, shop, *, production=False, destination=None):
    if production:
        from isolated_target import accepts_erp
        if (destination is not None and destination.isolated and shop == 'https://danks.store'
                and accepts_erp(destination, base=erp)):
            # Validated isolated acceptance target: production code path, its own ERPNext;
            # 'danks.store' is the logical channel identity, not a destination.
            return erp, shop
        if (erp, shop) != ('https://erp.danks.store', 'https://danks.store'):
            raise ValueError('Exact production order pilot pair required')
        return erp, shop
    return staging_pair(erp, shop)
