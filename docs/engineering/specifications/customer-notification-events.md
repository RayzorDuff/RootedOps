# Customer notification events

The contract between MushroomProcess, the RootedOps notification worker and WooCommerce. Operators use the
[commerce guide](../../operations/commerce.md#emails-to-customers).

- **MushroomProcess** owns the fact and its time.
- **RootedOps** (`integrations/commerce/shipment_notifications.py`) validates the evidence and delivers it.
- **WooCommerce** (`wordpress/dank-mu-plugins/rootedops-fulfillment.php`) owns recipient, template, mailer and the
  receipt on the order.

The recipient is always the billing address of the WooCommerce order. The event carries no address, name or email
text. There is no other mail transport.

## Events

| Milestone | Methods | Recorded fact | Email class `WC_Email_RootedOps_…` | Event key |
| --- | --- | --- | --- | --- |
| (native) | all | WooCommerce order status *processing* | WooCommerce `customer_processing_order` | WooCommerce |
| `preparing` | all | `assigned_at` of the first physical unit | `Order_Preparing` | `order:<id>:preparing` |
| `packaged` | carrier | box ready | none, status only | `<box>:packaged` |
| `ready_for_pickup` | carrier | usable postage, confirmed label, planned pickup or drop-off | `Shipment_Ready` | `<box>:ready_for_pickup:<tracking>` |
| `ready_for_local_delivery` | local delivery | box ready | `Local_Delivery_Ready` | `<box>:ready_for_local_delivery` |
| `ready_for_customer_pickup` | pickup | box ready | `Customer_Pickup_Ready` | `<box>:ready_for_customer_pickup` |
| `carrier_handover` | carrier | carrier custody | `Carrier_Handover` | `<box>:carrier_handover:<tracking>` |
| `local_delivery_started` | local delivery | departure | `Local_Delivery_Started` | `<box>:local_delivery_started` |
| `delivered` | carrier | delivery evidence | `Shipment_Delivered` | `<box>:delivered:<tracking>` |
| `local_delivery_completed` | local delivery | delivery evidence | `Local_Delivery_Completed` | `<box>:local_delivery_completed` |
| `customer_collected` | pickup | collection evidence | `Customer_Collected` | `<box>:customer_collected` |

The first physical assignment is the persisted start of fulfillment. Opening an order is not an event.

The plugin refuses a milestone that does not belong to the method, and tracking data on pickup and local delivery.
`partial_shipment` changes the wording to *Part of your order*.

## Once, and only when current

1. The worker keeps a private SQLite ledger with the event key as its identity.
2. WooCommerce stores a receipt for each key in the order meta `_rootedops_mp_fulfillment_events`, saves `sending`
   before it calls the mailer, and answers a known key with `duplicate`.
3. After a lost answer the worker reads the receipt before it does anything else.

Either record alone prevents a second email, so restoring one of the two databases does not repeat emails.

| Receipt | Meaning | Next run |
| --- | --- | --- |
| `sent` | The mailer accepted the email | Nothing |
| `recorded` | No email: turned off, or `email_withheld` | Nothing |
| `failed` | The mailer refused | Tries again |
| `sending` | The process ended while sending; the result is unknown | Reported as ambiguous, never sent again |

`email_withheld` is `superseded` when a later step already happened, and `late` when the fact is older than
`max_event_age_hours`. Raising the limit later does not send recorded steps. `cutoff_iso` excludes older orders and
events in both the worker and WooCommerce.

When the last email of the sequence was sent for at least one package, WooCommerce's *Completed order* email is suppressed.

## Tests

- `tests/test_commerce_shipment_notifications.py`: sequence for each method, retries, restarts, cutoffs and partial orders.
- `tests/test_commerce_notification_contract.py`: synthetic orders of every method that must send nothing: cancelled, refunded or held orders, reprinted labels and a restored ledger.
- `tests/php/commerce-customer-emails.php`: every email through the plugin, with recipient, wording and receipts.
- `tests/test_commerce_postage_deploy.py` and `tests/test_commerce_operating_defaults.py`: stopped timers.
