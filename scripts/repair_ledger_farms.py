"""List ledger entries saved without a farm, and the farm each should have.

    python scripts/repair_ledger_farms.py                 # dry run: every account, writes nothing
    python scripts/repair_ledger_farms.py --tenant 6      # dry run for one account
    python scripts/repair_ledger_farms.py --apply         # writes the farms that could be decided

The farm comes from the buyer the entry belongs to (app/services/ledger_farm_repair.py). Entries marked DECIDE have
none and are never written. Uses DATABASE_URL and names the database first.
"""
import argparse
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import create_app, db
from app.services.ledger_farm_repair import LedgerFarmRepair


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--tenant', type=int, help='only this account (tenant id)')
    parser.add_argument('--apply', action='store_true', help='write the farms that could be decided')
    parser.add_argument('--quiet', action='store_true', help='totals only, not one line per entry')
    args = parser.parse_args()

    with create_app().app_context():
        print(f'Database: {db.engine.url.host}/{db.engine.url.database}')
        findings = LedgerFarmRepair.findings(tenant_id=args.tenant)
        undecided = [row for row in findings if row.refused]
        for row in findings if not args.quiet else undecided:
            target = f'farm {row.proposed_farm_id}' if row.refused is None else f'DECIDE ({row.refused})'
            print(f'- entry {row.transaction_id}, account {row.tenant_id}, {row.day}, {row.kind}, {row.status} -> {target}')
        for (tenant_id, farm_id), count in sorted(Counter((r.tenant_id, r.proposed_farm_id) for r in findings).items(),
                                                  key=lambda item: (item[0][0], item[0][1] or 0)):
            print(f'  account {tenant_id}: {count} entr{"y" if count == 1 else "ies"} -> '
                  f'{"farm " + str(farm_id) if farm_id else "DECIDE"}')
        if args.apply:
            written = LedgerFarmRepair.apply(findings)
            db.session.commit()
            print(f'Applied: {written} entr{"y" if written == 1 else "ies"} now name their farm; {len(undecided)} left to decide.')
            return
        db.session.rollback()
        print(f'DRY RUN: {len(findings)} entr{"y" if len(findings) == 1 else "ies"} without a farm, '
              f'{len(undecided)} cannot be decided. Nothing written.')


if __name__ == '__main__':
    main()
