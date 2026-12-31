"""Load the reviewed, version-controlled statutory rules.

One file per tax year and revision: ``us-co-YYYY.rN.json``. A corrected
publication gets a new revision file; earlier revisions stay, so that a
calculation that recorded them can still be explained and reproduced. The rules
for a payment are chosen only by the date wages are paid. There is no fallback:
a year without approved rules cannot be paid.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date, datetime
from pathlib import Path

DATA_DIRECTORY = Path(__file__).parent / "data"
FILE_NAME = re.compile(r"^us-co-(\d{4})\.r(\d+)\.json$")
# "synthetic" rules exist only for rollover tests and are never used unless asked for.
STATUSES = ("approved", "draft", "synthetic")
SECTIONS = ("social_security", "medicare", "futa", "household", "federal_withholding",
            "colorado_withholding", "colorado_famli", "colorado_ui")
FILING_STATUSES = ("married_filing_jointly", "single_or_married_filing_separately", "head_of_household")


class RulesError(Exception):
    """Rules are missing, invalid or not approved."""


def as_date(value) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if not value:
        raise RulesError("A payment date is required to select tax rules.")
    return date.fromisoformat(str(value)[:10])


def _ascending(values, label):
    numbers = [float(value) for value in values]
    if not numbers or numbers[0] != 0 or numbers != sorted(set(numbers)):
        raise RulesError(f"{label}: thresholds must start at 0 and increase")


def validate(rules: dict) -> None:
    """Raise RulesError for incomplete or inconsistent rules."""
    year = rules.get("tax_year")
    label = f"tax rules {year} r{rules.get('revision')}"
    if rules.get("schema") != 1:
        raise RulesError(f"{label}: unsupported schema")
    if rules.get("status") not in STATUSES:
        raise RulesError(f"{label}: status must be one of {', '.join(STATUSES)}")
    start, end = as_date(rules.get("effective_from")), as_date(rules.get("effective_to"))
    if start != date(year, 1, 1) or end != date(year, 12, 31):
        raise RulesError(f"{label}: must be effective for exactly calendar year {year}")
    if not rules.get("sources") or not all(source.get("url") and source.get("edition") for source in rules["sources"]):
        raise RulesError(f"{label}: every source needs a url and an edition")
    missing = [name for name in SECTIONS if name not in rules]
    if missing:
        raise RulesError(f"{label}: missing {', '.join(missing)}")
    if rules.get("missing_certificate") not in ("single", "no_withholding"):
        raise RulesError(f"{label}: missing_certificate is not recognised")

    federal = rules["federal_withholding"]
    if federal.get("method") not in ("weekly_percentage", "annual_percentage"):
        raise RulesError(f"{label}: unknown federal withholding method")
    if federal["method"] == "annual_percentage" and set(federal.get("step_1g") or {}) != {"married_filing_jointly", "other"}:
        raise RulesError(f"{label}: annual method needs step_1g amounts")
    for schedule in ("standard", "step2"):
        for status in FILING_STATUSES:
            rows = federal.get("tables", {}).get(schedule, {}).get(status)
            if not rows:
                raise RulesError(f"{label}: no federal table for {schedule}/{status}")
            _ascending([row[0] for row in rows], f"{label} {schedule}/{status}")

    colorado = rules["colorado_withholding"]
    if set(colorado.get("default_subtraction") or {}) != set(FILING_STATUSES):
        raise RulesError(f"{label}: Colorado default subtraction needs every filing status")
    if colorado.get("method") == "graduated":
        _ascending([row[0] for row in colorado.get("brackets") or []], f"{label} Colorado brackets")
    elif colorado.get("method") != "flat" or "rate" not in colorado:
        raise RulesError(f"{label}: unknown Colorado withholding method")


def load_all(directory: Path | str | None = None) -> dict[int, list[dict]]:
    """Every rule file, validated, by tax year in revision order."""
    directory = Path(directory or DATA_DIRECTORY)
    years: dict[int, list[dict]] = {}
    for path in sorted(directory.glob("*.json")):
        match = FILE_NAME.match(path.name)
        if not match:
            raise RulesError(f"Unexpected tax rule file name: {path.name}")
        content = path.read_bytes()
        rules = json.loads(content)
        if (rules.get("tax_year"), rules.get("revision")) != (int(match.group(1)), int(match.group(2))):
            raise RulesError(f"{path.name}: tax_year and revision must match the file name")
        validate(rules)
        rules["sha256"] = hashlib.sha256(content).hexdigest()
        years.setdefault(rules["tax_year"], []).append(rules)
    for items in years.values():
        items.sort(key=lambda item: item["revision"])
    return years


def rules_for(payment_date, directory: Path | str | None = None, *, allow_synthetic: bool = False) -> dict:
    """The latest approved rules for wages paid on ``payment_date``."""
    paid = as_date(payment_date)
    usable = ("approved", "synthetic") if allow_synthetic else ("approved",)
    found = [item for item in load_all(directory).get(paid.year, []) if item["status"] in usable]
    if not found:
        raise RulesError(
            f"No approved payroll tax rules for wages paid in {paid.year}. "
            "Payroll for that year cannot be calculated until its rules are reviewed and installed."
        )
    return found[-1]


def rule_id(rules: dict) -> str:
    return f"{rules['jurisdiction']}-{rules['tax_year']}.r{rules['revision']}"
