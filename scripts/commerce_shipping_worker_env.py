#!/usr/bin/env python3
"""Project only carrier-worker settings from the private RootedOps dotenv."""
import argparse
import os
from pathlib import Path
import stat
import tempfile

KEYS = {
    'MP_SHIPPING_DATABASE_URL',
    *('MP_SHIPPING_USPS_' + key for key in (
        'ENVIRONMENT', 'ENABLED', 'PRODUCTION_AUTHORIZED', 'ADDRESS_VALIDATION_ENABLED',
        'TRACKING_ENABLED', 'TRACKING_API_VERSION',
        'PICKUP_ENABLED', 'PICKUP_PRODUCTION_AUTHORIZED', 'PICKUP_SITE_KEY',
        'PICKUP_PHONE', 'PICKUP_LOCATION', 'PICKUP_DOG_PRESENT', 'PICKUP_INSTRUCTIONS',
        'CLIENT_ID', 'CLIENT_SECRET', 'CRID', 'MID', 'MANIFEST_MID', 'ACCOUNT_NUMBER',
        'ACCOUNT_TYPE', 'RATE_INDICATOR', 'PROCESSING_CATEGORY',
    )),
    *('MP_SHIPPING_FROM_' + key for key in (
        'FIRST_NAME', 'LAST_NAME', 'STREET_ADDRESS', 'SECONDARY_ADDRESS', 'CITY', 'STATE', 'ZIP_CODE',
    )),
}


def project(source, destination):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    fd = os.open(source, flags)
    with os.fdopen(fd) as file:
        mode = os.fstat(file.fileno()).st_mode
        if not stat.S_ISREG(mode) or stat.S_IMODE(mode) & 0o077:
            raise ValueError('Private regular RootedOps dotenv required')
        lines = []
        seen = set()
        for line in file:
            name, separator, _ = line.partition('=')
            name = name.strip()
            if separator and name in KEYS:
                if name in seen:
                    raise ValueError('Duplicate shipping worker setting ' + name)
                seen.add(name)
                lines.append(line.rstrip('\r\n'))
    if not {'MP_SHIPPING_DATABASE_URL', 'MP_SHIPPING_USPS_ENVIRONMENT'} <= seen:
        raise ValueError('Missing shipping worker DSN or environment')
    fd, temporary = tempfile.mkstemp(dir=destination.parent)
    try:
        with os.fdopen(fd, 'w') as file:
            file.write('\n'.join(lines) + '\n')
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, destination)
    finally:
        Path(temporary).unlink(missing_ok=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('destination', type=Path)
    args = parser.parse_args()
    project(args.source, args.destination)
