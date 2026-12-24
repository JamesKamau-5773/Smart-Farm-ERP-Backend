"""Every new ledger entry and delivery names its farm (app/services/ledger_farm.py), and the repair of older ones."""
from __future__ import annotations

import io
import runpy
import sys
from contextlib import redirect_stdout
from decimal import Decimal
from pathlib import Path
from unittest import mock

from app import db
from app.models.finance import Delivery, Transaction, TransactionCategory, TransactionType
from app.models.user import Role
from app.services.delivery_service import DeliveryPrice, DeliveryService
from app.services.ledger_farm import LedgerFarmRefused
from app.services.ledger_farm_repair import LedgerFarmRepair
from app.utils.clock import farm_today, utc_now
from tests.base import BaseTestCase
from tests.factories import make_customer, make_farm, make_tenant


def entry(tenant_id, farm_id=None, **fields):
    return Transaction(**{'tenant_id': tenant_id, 'farm_id': farm_id, 'transaction_type': TransactionType.EXPENSE,
                          'category': TransactionCategory.FEED_PURCHASE, 'amount': Decimal('10'), 'timestamp': utc_now(), **fields})


class LedgerFarmGuardTests(BaseTestCase):
    def save(self, row):
        db.session.add(row)
        try:
            db.session.commit()
        except LedgerFarmRefused as refused:
            db.session.rollback()
            return refused.reason
        return row.farm_id

    def test_an_entry_without_a_farm_gets_the_accounts_only_farm(self):
        self.assertEqual(self.save(entry(self.tenant_id)), self.farm.id)

    def test_an_entry_is_refused_when_its_farm_cannot_be_decided(self):
        bare = make_tenant(name='No Farm Yet')
        several = make_tenant(name='Two Farms')
        first = make_farm(tenant=several, name='Upper')
        make_farm(tenant=several, name='Lower')
        db.session.commit()
        for label, row, answer in (
            ('no farm', entry(bare.id), 'no_farm'),
            ('several farms, none named', entry(several.id), 'several_farms'),
            ("another account's farm", entry(self.tenant_id, farm_id=first.id), 'other_farm'),
            ('several farms, one named', entry(several.id, farm_id=first.id), first.id),
        ):
            with self.subTest(label):
                self.assertEqual(self.save(row), answer)
        self.assertEqual(Transaction.query.filter(Transaction.tenant_id.in_((bare.id, self.tenant_id))).count(), 0)

    def test_a_delivery_without_a_farm_is_not_saved(self):
        bare = make_tenant(name='No Farm Yet')
        buyer = make_customer(tenant=bare, name='Kiosk', phone_number='0712000155', agreed_rate_per_liter=60, account_balance=0)
        db.session.commit()
        DeliveryService.record(buyer, DeliveryPrice.of(buyer, Decimal('5')), day=farm_today(), notes='', user_id=None)
        with self.assertRaises(LedgerFarmRefused):
            db.session.commit()
        db.session.rollback()
        self.assertEqual((Delivery.query.count(), Transaction.query.count()), (0, 0))

    def test_a_saved_delivery_names_the_sessions_farm_and_a_refusal_answers_422(self):
        headers = self.get_auth_headers(Role.FARMER)
        buyer = make_customer(tenant=self.tenant, name='Mama Cira', phone_number='0712000101', agreed_rate_per_liter=60, account_balance=0)
        db.session.commit()
        body = {'customer_id': buyer.id, 'date': farm_today().isoformat(), 'liters_delivered': 5}
        self.assertEqual(self.client.post('/api/finance/deliveries', headers=headers, json=body).status_code, 201)
        self.assertEqual([row.farm_id for row in Transaction.query.all()], [self.farm.id])
        with mock.patch('app.api.finance._current_farm_id', return_value=make_farm(tenant=make_tenant(name='Other'), name='X').id):
            response = self.client.post('/api/finance/deliveries', headers=headers, json={**body, 'confirm_repeat': True})
        self.assertEqual((response.status_code, response.get_json()['code'], response.get_json()['details']),
                         (422, 'LEDGER_FARM_REQUIRED', {'reason': 'other_farm'}))
        self.assertEqual((Delivery.query.count(), Transaction.query.count()), (1, 1))


class LedgerFarmRepairTests(BaseTestCase):
    def setUp(self):
        super().setUp()
        self.bare = make_tenant(name='No Farm Yet')
        db.session.commit()
        # Rows as the older code wrote them: straight to the table, without the guard.
        rows = [{'tenant_id': self.tenant_id}, {'tenant_id': self.tenant_id}, {'tenant_id': self.bare.id}]
        for row in rows:
            db.session.execute(Transaction.__table__.insert().values(
                transaction_type='DEBIT', category='MILK_SALE', amount=Decimal('60'), timestamp=utc_now(),
                status='POSTED', payment_status='UNPAID', **row))
        db.session.commit()

    def test_the_dry_run_lists_the_entries_and_changes_nothing(self):
        out = io.StringIO()
        script = Path(__file__).resolve().parents[1] / 'scripts' / 'repair_ledger_farms.py'
        with mock.patch.object(sys, 'argv', [str(script)]), mock.patch('app.create_app', return_value=self.app), redirect_stdout(out):
            runpy.run_path(str(script), run_name='__main__')
        printed = out.getvalue()
        self.assertIn(f'account {self.tenant_id}: 2 entries -> farm {self.farm.id}', printed)
        self.assertIn(f'account {self.bare.id}: 1 entry -> DECIDE', printed)
        self.assertIn('DECIDE (no_farm)', printed)
        self.assertIn('DRY RUN: 3 entries without a farm, 1 cannot be decided. Nothing written.', printed)
        db.session.expire_all()
        self.assertEqual(Transaction.query.filter(Transaction.farm_id.is_(None)).count(), 3)

    def test_applying_writes_only_the_decided_farms(self):
        written = LedgerFarmRepair.apply(LedgerFarmRepair.findings())
        db.session.commit()
        self.assertEqual(written, 2)
        self.assertEqual(sorted((row.tenant_id, row.farm_id) for row in Transaction.query.all()),
                         sorted([(self.tenant_id, self.farm.id)] * 2 + [(self.bare.id, None)]))

    def test_after_applying_the_farms_filtered_ledger_includes_them(self):
        from app.repositories.period_totals_repo import LedgerTotalsRepository
        from app.schemas.ledger_filters import LedgerFilters
        from app.services.ledger_account_scope import AccountScope
        from app.services.request_scope import FarmScope

        def farm_count():
            return LedgerTotalsRepository.totals(FarmScope(self.tenant_id, self.farm.id), LedgerFilters(), AccountScope()).count

        self.assertEqual(farm_count(), 0)
        LedgerFarmRepair.apply(LedgerFarmRepair.findings())
        db.session.commit()
        self.assertEqual(farm_count(), 2)

    def test_the_production_check_lists_what_is_missing_and_changes_nothing(self):
        make_farm(tenant=self.bare, name='Closed').is_active = False
        two = make_tenant(name='Two Farms')
        make_farm(tenant=two, name='North')
        make_farm(tenant=two, name='South')
        db.session.commit()
        out = io.StringIO()
        script = Path(__file__).resolve().parents[1] / 'scripts' / 'check_ledger_farms.py'
        with mock.patch.object(sys, 'argv', [str(script)]), mock.patch('app.create_app', return_value=self.app), \
                redirect_stdout(out), self.assertRaises(SystemExit) as finished:
            runpy.run_path(str(script), run_name='__main__')
        printed = out.getvalue()
        self.assertEqual(finished.exception.code, 1)
        self.assertIn('Accounts with no active farm: 1', printed)
        self.assertIn(f'- account {self.bare.id} No Farm Yet: active farms none', printed)
        self.assertIn('Accounts with more than one active farm: 1', printed)
        self.assertIn(f'- account {two.id} Two Farms', printed)
        self.assertIn('Ledger entries with no farm: 3', printed)
        self.assertIn(f'- account {self.tenant_id}: 2', printed)
        self.assertIn('Nothing was changed.', printed)
        db.session.expire_all()
        self.assertEqual(Transaction.query.filter(Transaction.farm_id.is_(None)).count(), 3)
