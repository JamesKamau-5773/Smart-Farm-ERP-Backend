"""Check, without changing anything, what the ledger-farm rule needs before transactions.farm_id can be NOT NULL.

    python scripts/check_ledger_farms.py              # every account
    python scripts/check_ledger_farms.py --tenant 6   # one account

Lists accounts with no active farm, accounts with more than one, and money entries (ledger entries, receipts)
with no farm. Runs in a read-only database transaction: PostgreSQL itself refuses any write. Uses DATABASE_URL
and names the database first. Exit code 0 when nothing was found, 1 otherwise.
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import text

from app import create_app, db
from app.services.ledger_farm_check import LedgerFarmCheck


def _account(row) -> str:
    farms = ', '.join(f'farm {farm_id}' for farm_id in row.active_farm_ids) or 'none'
    state = '' if row.account_active else ' (account inactive)'
    return f'- account {row.tenant_id} {row.name}{state}: active farms {farms}'


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--tenant', type=int, help='only this account (tenant id)')
    args = parser.parse_args()
    with create_app().app_context():
        print(f'Database: {db.engine.url.host}/{db.engine.url.database}')
        db.session.execute(text('SET TRANSACTION READ ONLY'))
        report = LedgerFarmCheck.report(args.tenant)
        db.session.rollback()

    print(f'Accounts with no active farm: {len(report.no_active_farm)}')
    for row in report.no_active_farm:
        print(_account(row))
    print(f'Accounts with more than one active farm: {len(report.several_active_farms)}')
    for row in report.several_active_farms:
        print(_account(row))
    for label, counts in (('Ledger entries with no farm', report.entries_without_farm),
                          ('Receipts with no farm', report.receipts_without_farm)):
        print(f'{label}: {sum(counts.values())}')
        for tenant_id, count in counts.items():
            print(f'- account {tenant_id}: {count}')
    print('Nothing was changed.')
    return 0 if report.clean else 1


if __name__ == '__main__':
    sys.exit(main())
