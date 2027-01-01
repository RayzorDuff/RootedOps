#!/usr/bin/env python3
"""Read-only: does every company have a Fiscal Year for today and for the coming weeks?

Nothing is created or changed; the database session is read only. Run it in the ERPNext backend, from the
deployment checkout, naming the site and optionally a date to check from and a number of days to look ahead:

    docker compose -f docker/docker-compose.yml exec -T erpnext-backend \
      bash -c 'cd sites && ../env/bin/python - "$@"' _ SITE [--as-of YYYY-MM-DD] [--days 60] \
      < scripts/check_fiscal_year_readiness.py

Exit code 0 when nothing is missing, 1 when something is.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys


def dates_to_cover(today: dt.date, utc_today: dt.date, days: int) -> list[dt.date]:
    """Posting dates the site may use: its own today, the UTC day commerce uses, New Year and the horizon."""
    horizon = today + dt.timedelta(days=days)
    found = {today, utc_today, horizon}
    for year in range(today.year + 1, horizon.year + 1):
        found.add(dt.date(year, 1, 1))
    return sorted(found)


def gaps(companies: list[str], years: list[dict], dates: list[dt.date]) -> list[dict]:
    """(company, date) pairs no enabled Fiscal Year covers. A year naming companies applies only to those."""
    missing = []
    for company in companies:
        for day in dates:
            if not any(not year["disabled"] and year["start"] <= day <= year["end"]
                       and (not year["companies"] or company in year["companies"]) for year in years):
                missing.append({"company": company, "date": day.isoformat()})
    return missing


def read(frappe) -> tuple[list[str], list[dict]]:
    years = [{"name": row.name, "start": row.year_start_date, "end": row.year_end_date, "disabled": bool(row.disabled),
              "companies": frappe.get_all("Fiscal Year Company", filters={"parent": row.name}, pluck="company")}
             for row in frappe.get_all("Fiscal Year",
                                       fields=["name", "year_start_date", "year_end_date", "disabled"],
                                       order_by="year_start_date asc")]
    return frappe.get_all("Company", pluck="name", order_by="name asc"), years


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("site")
    parser.add_argument("--as-of", type=dt.date.fromisoformat, help="check from this date instead of today")
    parser.add_argument("--days", type=int, default=60, help="how far ahead to look (default 60)")
    args = parser.parse_args(argv)

    import frappe
    from frappe.utils.scheduler import is_scheduler_disabled

    frappe.init(site=args.site)
    frappe.connect()
    try:
        frappe.db.rollback()
        frappe.db.sql("SET SESSION TRANSACTION READ ONLY")
        zone = frappe.db.get_single_value("System Settings", "time_zone")
        today = args.as_of or frappe.utils.getdate(frappe.utils.today())
        utc_today = args.as_of or dt.datetime.now(dt.timezone.utc).date()
        companies, years = read(frappe)
        dates = dates_to_cover(today, utc_today, args.days)
        missing = gaps(companies, years, dates)
        report = {
            "site": args.site, "site_time_zone": zone, "today": today.isoformat(),
            "checked_dates": [d.isoformat() for d in dates], "companies": len(companies),
            "fiscal_years": [{"name": y["name"], "start": y["start"].isoformat(), "end": y["end"].isoformat(),
                              "disabled": y["disabled"], "companies": y["companies"] or "all"} for y in years],
            "scheduler_disabled": bool(is_scheduler_disabled(verbose=False)),
            "missing": missing, "ready": bool(companies) and not missing,
        }
        print(json.dumps(report, indent=2))
        return 0 if report["ready"] else 1
    finally:
        frappe.db.rollback()
        frappe.destroy()


if __name__ == "__main__":
    sys.exit(main())
