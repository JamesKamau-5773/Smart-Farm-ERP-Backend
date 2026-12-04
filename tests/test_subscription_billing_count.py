"""BR-046: the tier is set by the animals on the herd register (``Cow.in_herd``), calves included."""
from decimal import Decimal

from app import db
from app.models.enums import CowStatus
from app.models.livestock import Cow
from app.models.subscription import SubscriptionPaymentRequest
from app.services import subscription_prices as prices
from app.services import subscription_service as service
from app.services.subscription_settlement import frozen_quote
from tests.factories import make_cow, make_tenant
from tests.payment_helpers import PaymentTestCase, mock_push


class BillingCountTestCase(PaymentTestCase):

    def _herd(self, count, *, prefix='H', **fields):
        for n in range(count):
            make_cow(tenant=self.tenant, tag_number=f'{prefix}-{n}', **fields)
        db.session.commit()

    def _departed(self, count):
        """Animals that left the farm but were never archived, and archived ones."""
        self._herd(count, prefix='S', status=CowStatus.SOLD.value)
        self._herd(count, prefix='D', status=CowStatus.DIED.value)
        self._herd(count, prefix='A', is_active=False)

    def _cli_status(self):
        result = self.app.test_cli_runner().invoke(
            args=['subscription', 'status', '--farm', f'tenant_{self.tenant_id}'])
        self.assertEqual(result.exit_code, 0, result.output)
        return result.output

    def test_sold_dead_and_archived_animals_do_not_count(self):
        self._herd(3, status=CowStatus.LACTATING.value)
        self._departed(4)
        make_cow(tenant=self.tenant, tag_number='AS-1', status=CowStatus.SOLD.value, is_active=False)
        other = make_tenant(name='Other farm')
        make_cow(tenant=other, tag_number='O-1')
        db.session.commit()
        self.assertEqual(service.active_cows(self.tenant_id), 3)

    def test_calves_count(self):
        self._herd(2, prefix='C', status=CowStatus.CALF.value)
        self._herd(1, status=CowStatus.DRY.value)
        self.assertEqual(service.active_cows(self.tenant_id), 3)

    def test_tier_boundaries_follow_the_herd_register(self):
        self._departed(10)   # never moves the tier
        for herd, tier in ((10, prices.SMALL), (11, prices.MEDIUM), (30, prices.MEDIUM), (31, prices.LARGE)):
            added = herd - service.active_cows(self.tenant_id)
            self._herd(added, prefix=f'B{herd}')
            quote = service.quote(self.tenant, 1)
            self.assertEqual((quote.active_cows, quote.tier.name), (herd, tier))

    def test_quote_status_and_session_agree(self):
        self._herd(9, status=CowStatus.LACTATING.value)
        self._herd(2, prefix='C', status=CowStatus.CALF.value)
        self._departed(5)
        quote = service.quote(self.tenant, 1)
        session = service.describe(self.tenant)
        status = self._cli_status()
        self.assertEqual((quote.active_cows, quote.tier.name), (11, prices.MEDIUM))
        self.assertEqual((session['active_cows'], session['tier'], session['monthly_price_kes']), (11, prices.MEDIUM, 2500))
        self.assertIn('  active_cows: 11', status)
        self.assertIn(f'  tier: {prices.MEDIUM}', status)

    def test_a_pending_request_keeps_its_frozen_price_when_animals_leave(self):
        self._herd(11)
        with mock_push():
            payment = self.start(self.owner_headers()).get_json()['payment']
        for cow in Cow.query.filter_by(tenant_id=self.tenant_id).limit(2):
            cow.status = CowStatus.SOLD.value
        db.session.commit()

        self.assertEqual(service.quote(self.tenant, 1).tier.name, prices.SMALL)   # a new quote sees the sale
        frozen = frozen_quote(db.session.get(SubscriptionPaymentRequest, payment['id']))
        self.assertEqual((frozen.tier.name, frozen.active_cows, frozen.amount_kes), (prices.MEDIUM, 11, Decimal('2500')))
