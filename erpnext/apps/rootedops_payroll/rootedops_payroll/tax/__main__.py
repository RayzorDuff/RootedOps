"""Annual rollover checks. Run from the app directory; no site is needed.

    python3 -m rootedops_payroll.tax validate
    python3 -m rootedops_payroll.tax compare 2026 2027
"""

import json
import sys

from .rules import RulesError, load_all, rule_id


def flatten(value, prefix=""):
    if isinstance(value, dict):
        for key in sorted(value):
            yield from flatten(value[key], f"{prefix}.{key}" if prefix else key)
    else:
        yield prefix, value


def main(argv):
    try:
        years = load_all()
    except (RulesError, ValueError) as exc:
        print(f"INVALID: {exc}")
        return 1
    if argv == ["validate"]:
        for year in sorted(years):
            for rules in years[year]:
                print(f"{rule_id(rules)} {rules['status']} sha256={rules['sha256'][:12]}")
        return 0
    if len(argv) == 3 and argv[0] == "compare":
        old, new = (dict(flatten(years[int(year)][-1])) for year in argv[1:])
        ignored = ("sha256", "sources", "notes")
        for key in sorted(set(old) | set(new)):
            if key not in ignored and old.get(key) != new.get(key):
                print(f"{key}\n  {argv[1]}: {json.dumps(old.get(key))}\n  {argv[2]}: {json.dumps(new.get(key))}")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
