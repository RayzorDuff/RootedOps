"""Review or apply the authorized ERP item-class map in its private site config."""

import argparse
import fcntl
import json
import os
from pathlib import Path
import tempfile
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'integrations/commerce'))
from tax_coverage import plan_coverage, reconcile_coverage
from tax_policy import load_policy


def private_load(path):
    if path.stat().st_mode & 0o077:
        raise ValueError('Private input file required')
    return json.loads(path.read_text())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--site-config', required=True, type=Path)
    parser.add_argument('--policy', required=True, type=Path)
    parser.add_argument('--required-items', required=True, type=Path)
    parser.add_argument('--extensions', type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--apply-reviewed')
    mode.add_argument('--check', action='store_true', help='Fail unless required approved classes are installed')
    args = parser.parse_args()
    os.umask(0o077)
    policy = load_policy(args.policy)
    required = private_load(args.required_items)
    if not isinstance(required, list) or not required or any(type(x) is not str or not x for x in required):
        raise ValueError('Explicit required Item list expected')
    extensions = private_load(args.extensions) if args.extensions else None
    key = 'commerce_tax_item_class_map'
    lock = args.site_config.with_name('commerce-live-order.lock')
    with lock.open('a') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        config = private_load(args.site_config)
        shipping_item = config.get('commerce_order_shipping_item')
        channel = config.get('commerce_channel_tax_policy') or {}
        if channel.get('enabled') and (not shipping_item or channel.get('shipping_item') != shipping_item):
            raise ValueError('Channel and ERP shipping Item configuration must agree')
        installed = config.get(key, {})
        plan = plan_coverage(policy, installed, required=required, extensions=extensions, shipping_item=shipping_item)
        if args.apply_reviewed:
            expected = reconcile_coverage(policy, installed, expected_digest=args.apply_reviewed,
                                          required=required, extensions=extensions, shipping_item=shipping_item)
            if expected != installed:
                config[key] = expected
                with tempfile.NamedTemporaryFile(mode='w', dir=lock.parent, delete=False) as out:
                    tmp = Path(out.name)
                    json.dump(config, out, indent=2)
                    out.write('\n')
                    out.flush()
                    os.fsync(out.fileno())
                try:
                    os.replace(tmp, args.site_config)
                finally:
                    tmp.unlink(missing_ok=True)
            readback = private_load(args.site_config).get(key, {})
            if readback != expected:
                raise ValueError('Classification readback differs')
            plan = plan_coverage(policy, readback, required=required, extensions=extensions, shipping_item=shipping_item)
        print(json.dumps(plan, sort_keys=True))
        if args.check and any(plan[key] for key in ('additions', 'conflicts', 'unexpected', 'blocked', 'unclassified')):
            return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
