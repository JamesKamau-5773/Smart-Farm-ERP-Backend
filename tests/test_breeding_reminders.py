"""The day-21 return-to-heat and day-45 pregnancy check reminders: scheduled by both create routes,
written once per farm, kind and insemination, never for a recorded outcome."""
from datetime import datetime, time, timedelta
from unittest import mock

from app import db
from app.models.livestock import BreedingLog
from app.models.notification import Notification, NotificationKind
from app.models.user import Role
from app.services.breeding_reminder_service import BreedingReminderService
from app.utils.clock import farm_timezone, farm_today
from tests.base import BaseTestCase
from tests.factories import make_cow, make_tenant

RETURN, CHECK = NotificationKind.RETURN_TO_HEAT_CHECK, NotificationKind.PREGNANCY_CHECK_DUE


def _tasks():
    """The Celery task module; imported once the app (and its Celery instance) exists."""
    from app.tasks import breeding_tasks
    return breeding_tasks


class ReminderSchedulingTests(BaseTestCase):
    def setUp(self):
        super().setUp()
        self.headers = self.get_auth_headers(role=Role.FARMER)
        self.cow = make_cow(tenant=self.tenant, tag_number='AI-1')
        db.session.commit()

    def _assert_scheduled(self, apply_async, log_id, ai_date):
        calls = sorted((c.kwargs['args'], c.kwargs['eta']) for c in apply_async.call_args_list)
        expected = sorted(
            ([self.tenant.id, log_id, kind], datetime.combine(ai_date + timedelta(days=days), time(6), tzinfo=farm_timezone()))
            for kind, days in ((RETURN, 21), (CHECK, 45))
        )
        self.assertEqual(calls, expected)

    def test_both_create_routes_schedule_both_reminders(self):
        ai_date = farm_today() - timedelta(days=3)
        payload = {'cow_id': self.cow.id, 'provided_by': 'VET', 'insemination_date': ai_date.isoformat()}
        for path, sire in (('/api/breeding', 'FR-1'), ('/api/operations/breeding-logs', 'FR-2')):
            payload['external_sire_code'] = sire
            with self.subTest(path=path), mock.patch.object(_tasks().send_breeding_reminder, 'apply_async') as apply_async:
                response = self.client.post(path, headers=self.headers, json=payload)
                self.assertEqual(response.status_code, 201, response.get_json())
                self._assert_scheduled(apply_async, response.get_json()['id'], ai_date)

    def test_moving_the_ai_date_schedules_again(self):
        log = BreedingLog(tenant_id=self.tenant.id, cow_id=self.cow.id, provided_by='VET', external_sire_code='FR-1',
                          insemination_date=farm_today() - timedelta(days=5), status='Pending')
        db.session.add(log)
        db.session.commit()
        new_date = farm_today() - timedelta(days=2)
        with mock.patch.object(_tasks().send_breeding_reminder, 'apply_async') as apply_async:
            response = self.client.put(f'/api/operations/breeding-logs/{log.id}', headers=self.headers, json={
                'cow_id': self.cow.id, 'provided_by': 'VET', 'external_sire_code': 'FR-1',
                'insemination_date': new_date.isoformat(),
            })
            self.assertEqual(response.status_code, 200, response.get_json())
            self._assert_scheduled(apply_async, log.id, new_date)

    def test_a_broker_outage_does_not_fail_the_insemination(self):
        with mock.patch.object(_tasks().send_breeding_reminder, 'apply_async', side_effect=ConnectionError):
            response = self.client.post('/api/breeding', headers=self.headers, json={
                'cow_id': self.cow.id, 'provided_by': 'VET', 'external_sire_code': 'FR-1',
                'insemination_date': farm_today().isoformat(),
            })
        self.assertEqual(response.status_code, 201, response.get_json())


class ReminderSendingTests(BaseTestCase):
    def _log(self, days_ago, status='Pending', tenant=None):
        tenant = tenant or self.tenant
        cow = make_cow(tenant=tenant, tag_number=f'R{tenant.id}-{days_ago}-{status}', name='Wanjiru')
        log = BreedingLog(tenant_id=tenant.id, cow_id=cow.id, status=status,
                          insemination_date=farm_today() - timedelta(days=days_ago))
        db.session.add(log)
        db.session.commit()
        return log

    def test_day_21_is_a_return_to_heat_reminder_written_once(self):
        log = self._log(21)
        self.assertEqual(BreedingReminderService.send(self.tenant.id, log.id, RETURN)['status'], 'created')
        self.assertEqual(BreedingReminderService.send(self.tenant.id, log.id, RETURN),
                         {'status': 'skipped', 'reason': 'duplicate'})
        notification = Notification.query.one()
        self.assertEqual((notification.tenant_id, notification.kind, notification.subject_id, notification.cow_id),
                         (self.tenant.id, RETURN, log.id, log.cow_id))
        self.assertIn('Watch Wanjiru for return to heat: 21 days since AI', notification.message_en)
        self.assertNotIn('Pregnancy check', notification.message_en)
        self.assertIn('atarudi kwenye joto', notification.message_sw)
        self.assertEqual(notification.due_date, farm_today())

    def test_day_45_is_a_pregnancy_check_reminder_written_once(self):
        log = self._log(45)
        self.assertEqual(BreedingReminderService.send(self.tenant.id, log.id, CHECK)['status'], 'created')
        self.assertEqual(BreedingReminderService.send(self.tenant.id, log.id, CHECK)['reason'], 'duplicate')
        notification = Notification.query.one()
        self.assertEqual(notification.kind, CHECK)
        self.assertIn('Pregnancy check due for Wanjiru: 45 days since AI', notification.message_en)
        self.assertIn('kupima mimba', notification.message_sw)

    def test_the_two_kinds_of_one_insemination_are_separate(self):
        log = self._log(45)
        log.insemination_date = farm_today() - timedelta(days=21)
        db.session.commit()
        self.assertEqual(BreedingReminderService.send(self.tenant.id, log.id, RETURN)['status'], 'created')
        log.insemination_date = farm_today() - timedelta(days=45)
        db.session.commit()
        self.assertEqual(BreedingReminderService.send(self.tenant.id, log.id, CHECK)['status'], 'created')
        self.assertEqual(sorted(n.kind for n in Notification.query.all()), sorted([RETURN, CHECK]))

    def test_recorded_outcomes_are_skipped(self):
        for status in ('Pregnant', 'Failed', 'Calved'):
            with self.subTest(status=status):
                log = self._log(45, status)
                for kind in (RETURN, CHECK):
                    self.assertEqual(BreedingReminderService.send(self.tenant.id, log.id, kind),
                                     {'status': 'skipped', 'reason': 'outcome_recorded'})
        self.assertEqual(Notification.query.count(), 0)

    def test_not_due_and_other_farms(self):
        early = self._log(10)
        self.assertEqual(BreedingReminderService.send(self.tenant.id, early.id, RETURN)['reason'], 'not_due')
        self.assertEqual(BreedingReminderService.send(self.tenant.id, self._log(21).id, CHECK)['reason'], 'not_due')
        stranger = self._log(21, tenant=make_tenant(name='Other farm'))
        self.assertEqual(BreedingReminderService.send(self.tenant.id, stranger.id, RETURN)['reason'],
                         'breeding_log_not_found')
        self.assertEqual(Notification.query.count(), 0)

    def test_the_celery_tasks_and_the_old_task_name(self):
        log = self._log(21)
        self.assertEqual(_tasks().send_breeding_reminder(self.tenant.id, log.id, RETURN)['status'], 'created')
        # A reminder queued under the old name before the rename: the same day-21 reminder, deduped.
        self.assertEqual(_tasks().send_pregnancy_check_reminder(self.tenant.id, log.cow_id, log.id),
                         {'status': 'skipped', 'reason': 'duplicate'})
        self.assertEqual(Notification.query.count(), 1)
