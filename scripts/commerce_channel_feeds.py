#!/usr/bin/env python3
"""Generate and validate replacement Google Merchant Center and Meta Commerce feeds (#155).

Read-only with respect to live Google, Meta, WooCommerce, and Ecwid accounts.
Writes validated local/staging feed files and diagnostic reports for operator review.
"""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "integrations/commerce"))

from channel_feeds import (
    build_feed_catalog,
    diff_legacy_vs_replacement_feeds,
    render_google_merchant_xml,
    render_meta_catalog_csv,
)
from ecwid_migrate import private_write


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_gen = sub.add_parser("generate", help="Generate Google Merchant XML and Meta Commerce CSV feeds")
    p_gen.add_argument("--erp", type=Path, required=True, help="Private ERPNext catalog snapshot JSON")
    p_gen.add_argument("--woo", type=Path, required=True, help="Private WooCommerce products/variations JSON")
    p_gen.add_argument("--shop-origin", default="https://dankmushrooms.net")
    p_gen.add_argument("--site-key", default="danks.store")
    p_gen.add_argument("--crosswalk", type=Path, default=None, help="Optional private offer/retailer ID crosswalk JSON")
    p_gen.add_argument("--mp-availability", type=Path, default=None, help="Optional MP availability JSON for stale-stock check")
    p_gen.add_argument("--google-xml", type=Path, required=True, help="Output Google Merchant RSS 2.0 XML path")
    p_gen.add_argument("--meta-csv", type=Path, required=True, help="Output Meta Commerce CSV path")
    p_gen.add_argument("--report", type=Path, required=True, help="Output JSON diagnostics report path")

    p_diff = sub.add_parser("diff-legacy", help="Compare legacy Ecwid feed JSON against generated replacement catalog")
    p_diff.add_argument("--legacy", type=Path, required=True, help="Exported legacy Ecwid feed JSON rows")
    p_diff.add_argument("--replacement-report", type=Path, required=True, help="Generated feed diagnostics report JSON")
    p_diff.add_argument("--channel", choices=("google", "meta"), default="google")
    p_diff.add_argument("--output", type=Path, required=True)

    args = parser.parse_args()

    if args.cmd == "generate":
        crosswalk = json.loads(args.crosswalk.read_text()) if args.crosswalk else None
        mp_avail = json.loads(args.mp_availability.read_text()) if args.mp_availability else None
        catalog = build_feed_catalog(
            json.loads(args.erp.read_text()),
            json.loads(args.woo.read_text()),
            shop_origin=args.shop_origin,
            site_key=args.site_key,
            id_crosswalk=crosswalk,
            mp_availability=mp_avail,
        )
        xml_text = render_google_merchant_xml(catalog["items"], shop_origin=args.shop_origin)
        csv_text = render_meta_catalog_csv(catalog["items"])

        args.google_xml.parent.mkdir(parents=True, exist_ok=True)
        args.google_xml.write_text(xml_text, encoding="utf-8")
        args.meta_csv.parent.mkdir(parents=True, exist_ok=True)
        args.meta_csv.write_text(csv_text, encoding="utf-8")
        private_write(args.report, catalog)
        summary = {k: v for k, v in catalog.items() if k not in ("items", "excluded")}
        print(json.dumps(summary, indent=2))
        return

    if args.cmd == "diff-legacy":
        legacy = json.loads(args.legacy.read_text())
        rep = json.loads(args.replacement_report.read_text())
        diff = diff_legacy_vs_replacement_feeds(legacy, rep["items"], channel=args.channel)
        private_write(args.output, diff)
        print(json.dumps(diff, indent=2))


if __name__ == "__main__":
    main()
