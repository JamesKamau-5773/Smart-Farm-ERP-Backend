"""The daily drying reminder: one notification per farm per day, for the people who can confirm drying."""
from datetime import timedelta
from unittest import mock

from app import db
from app.jobs.runner import run_job
from app.models.livestock import Cow
from app.models.notification import Notification, NotificationKind
from app.models.user import Role
from app.services.drying_reminder_service import DryingReminderService
from app.utils.clock import utc_now
from tests.drying_base import DryingTestCase
from tests.factories import make_tenant, make_user

JOB = 'send-drying-reminders'


class DryingReminderTests(DryingTestCase):
    def setUp(self):
        super().setUp()
        patcher = mock.patch('app.tasks.notification_tasks.send_email_task.delay')
        self.delay = patcher.start()
        self.addCleanup(patcher.stop)

    def told(self, offset=0):
        """Runs the reminder as on that day; the tags it lists, or None when nothing was sent."""
        before = {n.id for n in Notification.query}
        DryingReminderService.notify(self.tenant.id, self.day(offset))
        new = [n for n in Notification.query if n.id not in before]
        self.assertLessEqual(len(new), 1)
        return [cow['tag_number'] for cow in new[0].details['cows']] if new else None

    def test_14_days_before_on_the_day_and_every_7_days_after(self):
        self.pregnant('C1', 80)  # due in 20 days
        db.session.commit()
        sent = [offset for offset in range(0, 45) if self.told(offset)]
        self.assertEqual(sent, [6, 20, 27, 34, 41])
        self.assertEqual(Cow.query.one().status, 'Lactating')

    def test_a_missed_day_is_caught_up_once(self):
        self.pregnant('C1', 80)
        db.session.commit()
        self.assertEqual([offset for offset in (8, 9, 22, 23, 27) if self.told(offset)], [8, 22, 27])

    def test_a_dried_cow_is_no_longer_listed(self):
        cow = self.pregnant('C1', 60)
        db.session.commit()
        self.assertEqual(self.told(), ['C1'])
        self.dry_off(cow)
        self.assertIsNone(self.told(7))

    def test_ten_overdue_cows_give_one_notification_and_a_second_run_nothing(self):
        for number in range(10):
            self.pregnant(f'C{number}', 20 + number)
        make_tenant(name='Farm without cows')
        db.session.commit()
        first, second = run_job(JOB), run_job(JOB)
        self.assertEqual((first.status, first.summary), ('succeeded', {'farms': 2, 'created': 1, 'failed': 0}))
        self.assertEqual(second.summary, {'farms': 2, 'created': 0, 'failed': 0})
        notification = Notification.query.one()
        self.assertEqual((notification.kind, notification.cow_id, notification.due_date, len(notification.details['cows'])),
                         (NotificationKind.DRYING_REMINDER, None, self.today, 10))
        for number in range(10):
            self.assertIn(f'C{number}', notification.message_en)
            self.assertIn(f'C{number}', notification.message_sw)
        self.assertEqual(self.delay.call_count, 1)  # the owner, once

    def test_a_cow_added_after_todays_run_waits_for_tomorrow(self):
        self.pregnant('C1', 60)
        db.session.commit()
        self.assertEqual(self.told(), ['C1'])
        self.pregnant('C2', 60)
        db.session.commit()
        self.assertIsNone(self.told())
        self.assertEqual(self.told(1), ['C2'])

    def test_questions_and_cows_without_a_date_are_not_reminded(self):
        low = self.milking('LOW')
        self.milk(low, 0.5, 1, 2, 3, 4, 5)
        self.pregnant('UNDATED', None)
        db.session.commit()
        self.assertIsNone(self.told())

    def test_one_failing_farm_does_not_stop_the_others(self):
        self.pregnant('C1', 60)
        make_tenant(name='Broken')
        db.session.commit()
        real = DryingReminderService.notify
        with mock.patch.object(DryingReminderService, 'notify', side_effect=lambda tenant_id, today: (
                real(tenant_id, today) if tenant_id == self.tenant.id else 1 / 0)):
            summary = DryingReminderService.notify_all_farms(self.today)
        self.assertEqual(summary, {'farms': 2, 'created': 1, 'failed': 1})

    def test_it_reaches_everyone_who_can_confirm_drying_and_nobody_else(self):
        hand_headers = self.get_auth_headers(role=Role.FARM_HAND)
        hand = self.auth_user
        breeder = make_user(tenant=self.tenant, username='breeder', role=Role.FARM_HAND)
        breeder.page_access = ['breeding']
        make_user(tenant=make_tenant(name='Other farm'), username='stranger', role=Role.FARMER)
        self.pregnant('C1', 60)
        db.session.commit()
        self.assertEqual(self.told(), ['C1'])
        self.assertEqual({call.args[0]['to'] for call in self.delay.call_args_list}, {self.owner.email, hand.email})

        db.session.add(Notification(tenant_id=self.tenant.id, kind=NotificationKind.PREGNANCY_CHECK_DUE, subject_id=1,
                                    due_date=self.today, message_en='Check', message_sw='Kagua',
                                    created_at=utc_now() - timedelta(days=1)))
        db.session.commit()
        breeding = Notification.query.filter_by(kind=NotificationKind.PREGNANCY_CHECK_DUE).one().id
        body = self.client.get('/api/v1/notifications', headers=hand_headers).get_json()
        self.assertEqual(([i['kind'] for i in body['items']], body['unread_count']), (['DRYING_REMINDER'], 1))
        self.assertEqual(body['items'][0]['details']['cows'][0]['state'], 'due')
        self.assertEqual(self.client.patch(f'/api/v1/notifications/{breeding}/read', headers=hand_headers).status_code, 404)
        self.assertEqual(self.client.patch('/api/v1/notifications/read-all', headers=hand_headers).get_json(),
                         {'marked_read': 1, 'unread_count': 0})
        from app.services.notification_service import NotificationService
        listed = NotificationService.list_for(self.tenant.id, breeder, 1, 20)
        self.assertEqual([i['kind'] for i in listed['items']], ['PREGNANCY_CHECK_DUE'])
