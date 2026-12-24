"""Propose corrections for cows whose saved statuses contradict their records.

    python scripts/repair_cow_statuses.py                        # dry run: every farm, writes nothing
    python scripts/repair_cow_statuses.py --cows 42,55           # dry run for these animal ids
    python scripts/repair_cow_statuses.py --apply --cows 42,44   # writes the proposals for these cows only

``--apply`` needs ``--cows``: each cow is confirmed by a person first. Findings marked DECIDE have no
proposal and are never written; set those in the app. Uses DATABASE_URL and names the database first.
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import create_app, db
from app.models.livestock import Cow
from app.services.status_repair_service import StatusRepairService


def _words(values):
    return 'DECIDE' if values is None else ', '.join(f'{key}={value}' for key, value in values.items())


def _print_table(findings):
    for row in findings:
        print(f'- animal {row.cow_id}, farm {row.tenant_id}, {row.cow} [{row.kind}]\n'
              f'    current:  {_words(row.current)}\n'
              f'    proposed: {_words(row.proposed)}\n'
              f'    last milk: {row.last_milk or "none"} | last calving: {row.last_calving or "none"}\n'
              f'    reason: {row.reason}')


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--tenant', type=int, help='only this farm (tenant id); dry run only')
    parser.add_argument('--cows', type=lambda raw: [int(part) for part in raw.split(',')], help='animal ids, comma separated')
    parser.add_argument('--apply', action='store_true', help='write the proposals (needs --cows)')
    args = parser.parse_args()
    if args.apply and not args.cows:
        parser.error('--apply needs --cows with the confirmed animal ids.')

    with create_app().app_context():
        print(f'Database: {db.engine.url.host}/{db.engine.url.database}')
        if args.apply:
            written = StatusRepairService.apply(args.cows)
            _print_table(written)
            print(f'Applied {len(written)} correction(s).')
            return
        findings = StatusRepairService.findings(tenant_id=args.tenant, cow_ids=args.cows)
        _print_table(findings)
        found = {row.cow_id for row in findings}
        for cow in Cow.query.filter(Cow.id.in_(set(args.cows or ()) - found)).order_by(Cow.id):
            print(f'- animal {cow.id}, {cow.name} ({cow.tag_number}): nothing to correct')
        print(f'DRY RUN: {len(findings)} finding(s), nothing written. Archived animals are not checked.')


if __name__ == '__main__':
    main()
