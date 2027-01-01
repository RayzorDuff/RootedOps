"""Versioned read contract for ERPNext Purchase Receipt lines (#1, MushroomProcess #84).

Pure: no framework import and no writes. `build` needs an adapter with one method:

    read(request) -> {"time_zone": str, "receipts": [...], "lines": [...],
                      "batches": {bundle: [...]}, "returned": {row: number}}

The ERPNext adapter is in purchase_receipts.py; tests use a synthetic one. Prices, taxes, accounts
and addresses are not part of the contract. Quantities are decimal strings, never JSON floats.
"""
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

CONTRACT = "rootedops.purchase_receipt_lines"
VERSION = 1
MAX_DAYS = 92
MAX_ITEMS = 200
MAX_LINES = 500
SUBMITTED, CANCELLED = 1, 2


def normalize_request(payload):
    fields = {"company", "posted_from", "posted_to", "item_codes"}
    if not isinstance(payload, dict) or set(payload) != fields:
        raise ValueError("Unknown or missing purchase receipt request fields")
    company = payload["company"]
    if not isinstance(company, str) or not company.strip() or len(company) > 140:
        raise ValueError("One ERPNext company is required")
    try:
        start, end = (date.fromisoformat(payload[key]) for key in ("posted_from", "posted_to"))
    except (TypeError, ValueError):
        raise ValueError("Posting dates must be YYYY-MM-DD") from None
    if not 0 <= (end - start).days < MAX_DAYS:
        raise ValueError(f"The posting window must be 1 to {MAX_DAYS} days")
    items = payload["item_codes"]
    if (not isinstance(items, list) or not 0 < len(items) <= MAX_ITEMS
            or any(not isinstance(i, str) or not i.strip() or len(i) > 140 for i in items)
            or len(set(items)) != len(items)):
        raise ValueError(f"1 to {MAX_ITEMS} distinct ERPNext Item codes are required")
    return {"company": company.strip(), "posted_from": start.isoformat(),
            "posted_to": end.isoformat(), "item_codes": sorted(items)}


def number(value):
    """ERPNext Float fields as an exact decimal string of the stored value."""
    value = Decimal(str(value or 0))
    if not value.is_finite():
        raise ValueError("ERPNext returned a quantity that is not a number")
    return format(value.normalize(), "f") if value else "0"


def _utc(value, zone):
    """ERPNext stores local time of the site without an offset. An hour repeated in autumn means the first."""
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    return value.replace(tzinfo=zone).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _clock(value):
    """Frappe returns Time fields as timedelta."""
    if isinstance(value, timedelta):
        return (datetime.min + value).time()
    return time.fromisoformat(value) if isinstance(value, str) else value


def _batches(line, bundles):
    if line.get("serial_and_batch_bundle"):
        totals = {}
        for entry in bundles.get(line["serial_and_batch_bundle"], []):
            if entry.get("batch_no"):
                totals[entry["batch_no"]] = totals.get(entry["batch_no"], 0) + Decimal(str(entry["qty"] or 0))
        return [{"batch_no": name, "stock_qty": number(totals[name])} for name in sorted(totals)]
    if line.get("batch_no"):
        return [{"batch_no": line["batch_no"], "stock_qty": number(line["stock_qty"])}]
    return []


def build(payload, adapter, now=None):
    """One complete snapshot of a posting window, or an error. Never a silently shortened list."""
    request = normalize_request(payload)
    # Before the read: a later snapshot must not look older than this one.
    observed = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    data = adapter.read(request)
    zone = ZoneInfo(data["time_zone"])
    receipts = {r["name"]: r for r in data["receipts"]}
    if len(data["lines"]) > MAX_LINES:
        raise ValueError(f"More than {MAX_LINES} receipt lines; use a shorter posting window")
    lines = []
    for line in sorted(data["lines"], key=lambda row: (row["parent"], row["idx"], row["name"])):
        receipt = receipts[line["parent"]]
        posted = receipt["posting_date"]
        posted = date.fromisoformat(posted) if isinstance(posted, str) else posted
        if (receipt["company"] != request["company"] or receipt["docstatus"] not in (SUBMITTED, CANCELLED)
                or receipt.get("is_return") or line["item_code"] not in request["item_codes"]
                or not request["posted_from"] <= posted.isoformat() <= request["posted_to"]):
            raise ValueError("The adapter returned a receipt line outside the request")
        moment = _clock(receipt["posting_time"])
        lines.append({
            "source_key": f"erpnext:{request['company']}:Purchase Receipt:{receipt['name']}:{line['name']}",
            "receipt": receipt["name"], "row": line["name"],
            "docstatus": receipt["docstatus"], "erp_status": receipt["status"],
            "item_code": line["item_code"], "item_name": line.get("item_name") or "",
            "description": (line.get("description") or "")[:500],
            "supplier": receipt["supplier"], "supplier_name": receipt.get("supplier_name") or "",
            # qty is the accepted quantity in ERPNext; rejected goods are in another warehouse.
            "qty": number(line["qty"]), "rejected_qty": number(line.get("rejected_qty")),
            "returned_qty": number(data["returned"].get(line["name"])),
            "uom": line["uom"], "conversion_factor": number(line["conversion_factor"]),
            "stock_qty": number(line["stock_qty"]), "stock_uom": line["stock_uom"],
            "warehouse": line.get("warehouse") or "", "batches": _batches(line, data["batches"]),
            # ERPNext has no standard field for the lot number of the supplier.
            "vendor_lot": line.get("vendor_lot") or None,
            "purchase_order": line.get("purchase_order") or None,
            "posting_date": posted.isoformat(), "posting_time": moment.isoformat(),
            "received_at": _utc(datetime.combine(posted, moment), zone),
            "modified_at": _utc(receipt["modified"], zone),
        })
    return {"contract": CONTRACT, "version": VERSION,
            "source": {"system": "erpnext", "time_zone": data["time_zone"]},
            "query": request, "observed_at": observed.strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
            "complete": True, "lines": lines}
