"""Current ERPNext product identity and tax classification for checkout.

ERPNext decides which Item a WooCommerce product is and how that Item is classified. Checkout reads
both when a customer buys; there is no list of approved products. The installed checkout policy keeps
the tax rules. Identities and classes that it recorded before ERPNext held them stay usable, but any
ERPNext record takes precedence.
"""
import json
import ssl
import time
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPSHandler, Request, build_opener

from destination_jurisdiction import RefuseRedirect
from orders import OrderReview

AUTHORIZATION_ENV = 'COMMERCE_CATALOG_ERP_READ_AUTHORIZATION'
ORIGIN_ENV = 'COMMERCE_CATALOG_ERP_ORIGIN'
CA_ENV = 'COMMERCE_ISOLATED_CA_FILE'
METHOD = '/api/method/rootedops_commerce.item_tax_review.checkout_products'
TIMEOUT = 3  # WooCommerce waits seven seconds for the whole calculation.
FRESH, STALE = 30, 3600
LIMIT = 262144


def fetch(origin, authorization, query, *, ca_file=None):
    context = ssl.create_default_context(cafile=ca_file)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    opener = build_opener(HTTPSHandler(context=context), RefuseRedirect)
    request = Request(f'{origin}{METHOD}?{urlencode(query)}', headers={
        'Authorization': authorization, 'Accept': 'application/json', 'User-Agent': 'RootedOps-Commerce/1.0'})
    with opener.open(request, timeout=TIMEOUT) as response:
        raw = response.read(LIMIT + 1)
    if len(raw) > LIMIT:
        raise ValueError('Bounded ERPNext product response required')
    return json.loads(raw)['message']


class ErpProducts:
    """Read-through cache. It never decides anything: only complete ERPNext answers are reused."""

    def __init__(self, origin, authorization, site_key, *, ca_file=None, call=fetch, clock=time.monotonic):
        parts = urlsplit(origin)
        if (parts.scheme != 'https' or not parts.hostname or parts.username or parts.password
                or parts.path not in ('', '/') or parts.query or parts.fragment):
            raise ValueError('Explicit HTTPS ERPNext origin required')
        self.origin, self.authorization, self.site_key = origin.rstrip('/'), authorization, site_key
        # A private CA is for isolated .test hosts only, never for a production name.
        self.ca_file = ca_file if ca_file and parts.hostname.endswith('.test') else None
        self.call, self.clock, self.cache = call, clock, {}

    def lookup(self, products, retained, day):
        """``products`` are sellable WooCommerce IDs; ``retained`` maps some to an earlier recorded Item."""
        now = self.clock()
        self.cache = {key: row for key, row in self.cache.items() if key[0] == day and now - row[0] < STALE}
        found, missing = {}, []
        for product in products:
            hit = self.cache.get((day, product, retained.get(product)))
            if hit and now - hit[0] < FRESH:
                found[product] = hit[1]
            else:
                missing.append(product)
        if not missing:
            return found
        items = sorted({retained[product] for product in missing if product in retained})
        try:
            answer = self.call(self.origin, self.authorization, dict(
                site_key=self.site_key, products=json.dumps(missing), items=json.dumps(items)), ca_file=self.ca_file)
            if answer['day'] != day:
                raise ValueError('ERPNext and checkout disagree about the current date')
            for product in missing:
                row = answer['products'].get(product)
                state = answer['items'].get(row['item'] if row else retained.get(product)) or {}
                found[product] = dict(mapping=row, disabled=state.get('disabled'), review=state.get('review'))
        except (OSError, AttributeError, KeyError, TypeError, ValueError) as error:
            reason = f'erp_http_{error.code}' if isinstance(error, HTTPError) else 'erp_unreachable' \
                if isinstance(error, OSError) else 'erp_invalid_response'
            for product in missing:
                hit = self.cache.get((day, product, retained.get(product)))
                if hit is None:
                    raise OrderReview('catalog_identity_unavailable', reason=reason) from error
                found[product] = hit[1]
            return found
        for product in missing:
            if found[product]['review']:  # A missing classification is read again on the next request.
                self.cache[(day, product, retained.get(product))] = (now, found[product])
        return found


def configured(settings, environment):
    authorization, origin = environment.get(AUTHORIZATION_ENV), environment.get(ORIGIN_ENV)
    if not authorization or not origin:
        return None
    return ErpProducts(origin, authorization, settings['channel_tax_policy']['site_key'],
                       ca_file=environment.get(CA_ENV))


def resolve(config, products, catalog, day):
    """Return (mappings, item_tax) for these products, or name what is really missing.

    ``item_tax`` holds the ERPNext reviews that apply. The signed checkout evidence carries it, and
    ERPNext compares it with its own immutable review before it books the order.
    """
    recorded, classes = config.get('mappings') or {}, config['channel_tax_policy']['item_classes']
    products = list(dict.fromkeys(str(product) for product in products))
    if catalog is None:
        return recorded, {}
    retained = {product: recorded[product]['erp_item_code'] for product in products if product in recorded}
    rows, mappings, item_tax = catalog.lookup(products, retained, day), {}, {}
    for product in products:
        row = rows[product]
        mapping, review = row['mapping'], row['review']
        if mapping is None and product not in recorded:
            raise OrderReview('item_unmapped', reason='erp_mapping_missing')
        if mapping is None:
            mapping = recorded[product]
        elif mapping.get('ambiguous'):
            raise OrderReview('item_mapping_review', reason='erp_mapping_ambiguous')
        else:
            mapping = dict(erp_item_code=mapping['item'], sku=mapping['sku'], product_id=mapping['product_id'],
                           ecommerce_id=mapping['ecommerce_id'])
        item = mapping['erp_item_code']
        if row['disabled'] is not False:
            raise OrderReview('item_disabled', reason='erp_item_disabled' if row['disabled'] else 'erp_item_missing')
        if review:
            item_tax[item] = {key: review[key] for key in ('review_id', 'commercial_class', 'gis_classification')}
        elif classes.get(item) in (None, 'shipping'):
            raise OrderReview('tax_classification_review', reason='erp_item_unclassified')
        mappings[product] = mapping
    return mappings, item_tax
