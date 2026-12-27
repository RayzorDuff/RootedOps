# Variable product families and package-to-order liquid cultures

Status: implemented in source; not deployed. Governing issues: MushroomProcess #151, #152, #153, #198 and
RootedOps #238.

## Context

WooCommerce variable products were recognised (link verification, stock publication) but never created or
published. Each catalog mapping is one sellable specification with its own SKU, ERPNext Item, price, tax
classification and inventory pool. Liquid culture (LC) syringes are additionally sold from flask volume before
any syringe exists.

## Decision

Presentation and availability are independent.

| Concern | Owner | Record |
| --- | --- | --- |
| Family, attributes, valid combinations | MushroomProcess | `mp_product_families`, `mp_product_family_variations` |
| One sellable variation | MushroomProcess mapping | `ecommerce` + `mp_catalog_mappings` |
| Item, price, tax class per variation | ERPNext | its own Item |
| Parent title, descriptions, SEO | ERPNext | Commercial Product Content of a non-sales anchor Item `MPF-<KEY>` |
| Parent, variations, dropdowns, cart | WooCommerce | native variable product |
| Package-to-order capacity and allocation | MushroomProcess | `mp_lc_specs`, `mp_lc_allocations` |
| Cross-application writes | the existing reviewed catalog request worker | no new writer, service or timer |

### Identity

| Object | SKU | `_rootedops_source_key` |
| --- | --- | --- |
| Parent | `MPF-<KEY>` | `mp-family:<key>` |
| Variation | the mapping's SKU | the mapping's source key |

A sellable thing's source key is read from the variation itself. A variation linked before families existed has
no own key; its parent's key is then read, as before. A parent is never a stock pool and never a mapping.

### Families

- A family is configuration, not code. It declares one or more attributes, each `choice` or `weight` (with a unit).
- Only explicitly enrolled combinations exist. Nothing is generated from the options.
- An attribute named `strain` takes its value from the mapping's strain. A `weight` value must agree with the
  mapping's declared size.
- One mapping belongs to at most one family. Two variations cannot use one inventory pool; distinct weights need
  distinct inventory specifications.
- Option labels are stable once enrolled. Catalog visibility belongs to the family.
- A zero-stock approved variation stays published and out of stock. Backorders stay off.
- A retired variation is disabled, never deleted.

### Publication

The request worker creates the anchor content, then the draft parent, then a disabled (`private`) variation.
Publishing a variation publishes the parent with the anchor's content and the variation with its own content and
price. Variation publication never writes child content to the parent.

## Package-to-order liquid culture

Only a mapping with a reviewed `mp_lc_specs` row uses it. No family, category or name implies it.

A specification records: syringe volume, packaging loss, dead volume per flask, protected cultivation reserve
per flask, accepted flask stages, the lawful category (`gourmet` or `functional`) and who reviewed eligibility.
No value has a default. Its mapping must be a Products-only specification (blank lifecycle status) of a syringe
item with a strain, and at most one enabled specification exists per strain.

```
capacity  = Σ over eligible flasks floor((remaining − dead − reserve) / (syringe + loss))
available = eligible finished units + capacity − reservations
```

Flasks are never pooled. Unknown volume, another stage, an expired or excluded location, or retirement gives a
flask no capacity.

- **Reserve:** order intake reserves as before, under the same advisory lock. A deferred constraint trigger then
  allocates the part that finished units cannot cover to specific flasks, earliest use-by first.
- **Protect:** no draw may take a flask below its allocated volume plus dead volume. The protected reserve stays
  available to cultivation.
- **Package:** the operator converts an allocation through the existing syringe drawing function. It creates real
  Products, deducts volume and loss, and earmarks the Products for the order line in one transaction.
- **Fulfil:** the existing assignment, packing, shipping, delivery and pickup paths are unchanged.
- **Cancel:** before packaging the capacity returns; after packaging the finished units are released and volume is
  not restored.
- **Loss or contamination:** the flask stops counting at once, the line shows a shortage, and availability falls.
  Nothing substitutes another strain.

Disabling a specification removes its capacity from new availability and keeps existing allocations.

## Consequences

- One syringe size per strain. Another size needs a capacity-sharing design first.
- Market allocation is expressed as an inactive or excluded storage location, or as protected reserve.
- Every value in a specification is an operator decision recorded before the first sale.
