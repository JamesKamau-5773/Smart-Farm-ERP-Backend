"""List milk records saved more than once for the same cow, milking date and session. Changes nothing.

    python scripts/list_duplicate_milk.py              # every farm
    python scripts/list_duplicate_milk.py --tenant 6   # one farm

Runs in a read-only database transaction: PostgreSQL itself refuses any write. Uses DATABASE_URL and
names the database first.
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import text

from app import create_app, db
from app.services.milk_duplicate_report import duplicate_sets


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--tenant', type=int, help='only this farm (tenant id)')
    args = parser.parse_args()
    with create_app().app_context():
        print(f'Database: {db.engine.url.host}/{db.engine.url.database}')
        db.session.execute(text('SET TRANSACTION READ ONLY'))
        sets = duplicate_sets(args.tenant)
        for found in sets:
            print(f'- farm {found.tenant_id} {found.farm}, animal {found.cow_id} {found.cow}, '
                  f'{found.milking_date} {found.session}')
            for record in found.records:
                print(f'    record {record.id}: {record.litres} L, saved at {record.saved_at:%H:%M:%S}, '
                      f'{record.source}, {record.status}')
        db.session.rollback()
        extra = sum(len(found.records) - 1 for found in sets)
        print(f'{len(sets)} duplicate set(s), {extra} record(s) more than one each. Nothing was changed.\n'
              'The time is when the record was saved, farm time. The day it was saved is not stored.')


if __name__ == '__main__':
    main()
