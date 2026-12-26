#!/usr/bin/env python3
"""Merge reviewed cash configuration into a private ERP site config copy."""
import argparse
from decimal import Decimal, InvalidOperation
import json
import os
import re
from pathlib import Path
ALLOWED={'enabled','evidence_hmac','company','cash_account','mode_of_payment','approved_orders'}
def merge(site,patch):
 if set(patch)-ALLOWED:raise ValueError('Unknown cash configuration key')
 cash=dict(site.get('commerce_cash_accounting') or {})
 cash.update(patch)
 if type(cash.get('enabled')) is not bool:raise ValueError('Explicit enabled flag required')
 if cash['enabled']:
  if len(cash.get('evidence_hmac') or '')<32 or not cash.get('company') or not cash.get('cash_account') or not isinstance(cash.get('approved_orders'),dict):
   raise ValueError('Reviewed company, cash account, evidence key and approvals required')
 return dict(site,commerce_cash_accounting=cash)
def routine(site, env, *, replace_key=False):
    """The ERPNext settings for orders paid in cash, taken from the private .env values."""
    policy = dict(site.get('commerce_routine_order') or {})
    if not policy.get('company') or policy.get('gift_only') is True:
        raise ValueError('ERPNext has no commerce_routine_order policy for paid orders')
    values = {name: env.get(name, '').strip('"\'') for name in (
        'COMMERCE_CASH_ACCOUNT', 'COMMERCE_CASH_REVIEW_REFERENCE', 'COMMERCE_CASH_EVIDENCE_KEY')}
    missing = [name for name, value in values.items() if not value]
    if missing:
        raise ValueError('Set in .env: ' + ', '.join(missing))
    key = values['COMMERCE_CASH_EVIDENCE_KEY']
    if len(key) < 32:
        raise ValueError('COMMERCE_CASH_EVIDENCE_KEY needs at least 32 characters')
    installed = (site.get('commerce_cash_accounting') or {}).get('evidence_hmac')
    if installed and installed != key and not replace_key:
        raise ValueError('ERPNext already has a different cash evidence key; review it, then use --replace-key')
    limit = env.get('COMMERCE_CASH_MAX_ORDER_TOTAL', '').strip('"\'') or str(policy.get('max_order_total') or '')
    try:
        amount = Decimal(limit)
    except InvalidOperation:
        amount = Decimal(0)
    if not amount.is_finite() or amount <= 0 or amount != amount.quantize(Decimal('0.01')):
        raise ValueError('COMMERCE_CASH_MAX_ORDER_TOTAL must be a positive amount in USD')
    policy['cash'] = dict(policy.get('cash') or {}, enabled=True, cash_account=values['COMMERCE_CASH_ACCOUNT'],
                          review_reference=values['COMMERCE_CASH_REVIEW_REFERENCE'], max_order_total=limit)
    legacy = dict(site.get('commerce_cash_accounting') or {'enabled': False}, evidence_hmac=key)
    return dict(site, commerce_routine_order=policy, commerce_cash_accounting=legacy)


def wordpress_env(source, enabled):
 if enabled not in ('0','1'):raise ValueError('Explicit cash flag 0 or 1 required')
 pattern=r'^(?:export\s+)?DANK_MP_CASH_ENABLED\s*=.*$'
 matches=re.findall(pattern,source,re.M)
 if len(matches)>1:raise ValueError('Duplicate cash flags require review')
 line='DANK_MP_CASH_ENABLED='+enabled
 return re.sub(pattern,line,source,flags=re.M) if matches else source.rstrip('\n')+'\n'+line+'\n'

def main():
 p=argparse.ArgumentParser(description=__doc__)
 p.add_argument('--site-config',type=Path);p.add_argument('--cash-config',type=Path);p.add_argument('--wordpress-env',type=Path);p.add_argument('--cash-enabled',choices=('0','1'));p.add_argument('--output',type=Path,required=True)
 p.add_argument('--dotenv',type=Path,help='Take the settings for orders paid in cash from this private .env (with --site-config)')
 p.add_argument('--replace-key',action='store_true',help='With --dotenv: replace a different installed cash evidence key')
 a=p.parse_args()
 inputs=[a.wordpress_env] if a.wordpress_env else [a.site_config,a.dotenv or a.cash_config]
 if any(path is None for path in inputs):p.error('Choose a private WordPress env plus --cash-enabled, or both ERP config inputs')
 for path in inputs:
  if path.stat().st_mode & 0o077:raise ValueError('Private input mode 600 required')
 if a.wordpress_env:
  result=wordpress_env(a.wordpress_env.read_text(),a.cash_enabled)
 elif a.dotenv:
  from commerce_credentials import settings
  site=routine(json.loads(a.site_config.read_text()),settings(a.dotenv.read_text()),replace_key=a.replace_key)
  cash=site['commerce_routine_order']['cash']
  print(f"Company {site['commerce_routine_order']['company']}: cash account {cash['cash_account']}, at most {cash['max_order_total']} USD per order")
  result=json.dumps(site,indent=2)+'\n'
 else:
  result=json.dumps(merge(json.loads(a.site_config.read_text()),json.loads(a.cash_config.read_text())),indent=2)+'\n'
 with os.fdopen(os.open(a.output,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),'w') as f:f.write(result)
 print('Wrote private configuration copy; existing settings preserved. No deployment performed.')
if __name__=='__main__':main()
