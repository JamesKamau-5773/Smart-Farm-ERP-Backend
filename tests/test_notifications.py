"""Notifications: per-user read state, ordering and unread_count, farm scoping, access, language
and email (one per recipient, never blocking the notification)."""
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import mock

from app import db
from app.models.notification import Notification, NotificationKind
from app.models.user import Role
from app.services.notification_service import NotificationService, user_language
from tests.base import BaseTestCase
from tests.factories import make_cow, make_tenant, make_user

KIND = NotificationKind.PREGNANCY_CHECK_DUE


def _email_task():
    from app.tasks import notification_tasks  # once the app (and its Celery) exists
    return notification_tasks.send_email_task


class NotificationTestCase(BaseTestCase):
    def setUp(self):
        super().setUp()
        self.vet_headers = self.get_auth_headers(role=Role.VET)   # breeding page: a recipient
        self.vet = self.auth_user
        self.headers = self.get_auth_headers(role=Role.FARMER)    # the owner
        self.owner = self.auth_user
        self.cow = make_cow(tenant=self.tenant, name='Wanjiru')
        db.session.commit()
        self.email = mock.patch.object(_email_task(), 'delay')
        self.delay = self.email.start()
        self.addCleanup(self.email.stop)

    def _notify(self, subject_id, minutes_ago, tenant=None, kind=KIND):
        tenant = tenant or self.tenant
        new_id = NotificationService.create_once(
            tenant_id=tenant.id, kind=kind, subject_id=subject_id, cow_id=None, due_date=date(2026, 12, 1),
            message_en=f'Check {subject_id}', message_sw=f'Kagua {subject_id}',
        )
        notification = db.session.get(Notification, new_id)
        notification.created_at = datetime(2026, 12, 1, 12, tzinfo=timezone.utc) - timedelta(minutes=minutes_ago)
        db.session.commit()
        return new_id

    def _list(self, headers=None, **params):
        response = self.client.get('/api/v1/notifications', headers=headers or self.headers, query_string=params)
        self.assertEqual(response.status_code, 200, response.get_json())
        return response.get_json()


class ReadStateTests(NotificationTestCase):
    def test_unread_first_then_newest_and_read_state_is_per_user(self):
        oldest, middle, newest = self._notify(1, 30), self._notify(2, 20), self._notify(3, 10)
        body = self._list()
        self.assertEqual(([item['id'] for item in body['items']], body['unread_count']), ([newest, middle, oldest], 3))

        response = self.client.patch(f'/api/v1/notifications/{newest}/read', headers=self.headers)
        self.assertEqual(response.status_code, 200, response.get_json())
        self.assertEqual((response.get_json()['read'], response.get_json()['unread_count']), (True, 2))
        again = self.client.patch(f'/api/v1/notifications/{newest}/read', headers=self.headers).get_json()
        self.assertEqual((again['read_at'], again['unread_count']), (response.get_json()['read_at'], 2))

        body = self._list()
        self.assertEqual([(item['id'], item['read']) for item in body['items']],
                         [(middle, False), (oldest, False), (newest, True)])
        self.assertEqual(body['unread_count'], 2)
        # The vet's own state is untouched.
        self.assertEqual(self._list(self.vet_headers)['unread_count'], 3)

    def test_read_all_is_per_user(self):
        for subject in (1, 2, 3):
            self._notify(subject, subject)
        self.client.patch(f'/api/v1/notifications/{self._list()["items"][0]["id"]}/read', headers=self.headers)
        result = self.client.patch('/api/v1/notifications/read-all', headers=self.headers).get_json()
        self.assertEqual(result, {'marked_read': 2, 'unread_count': 0})
        self.assertTrue(all(item['read'] for item in self._list()['items']))
        self.assertEqual(self._list(self.vet_headers)['unread_count'], 3)

    def test_paging_and_item_shape(self):
        for subject in range(1, 4):
            self._notify(subject, subject)
        body = self._list(per_page=2, page=2)
        self.assertEqual(body['meta'], {'page': 2, 'per_page': 2, 'total': 3, 'pages': 2})
        self.assertEqual(body['unread_count'], 3)
        item = body['items'][0]
        self.assertEqual(set(item), {'id', 'kind', 'message', 'details', 'cow_id', 'breeding_log_id', 'related_date',
                                     'created_at', 'read', 'read_at'})
        self.assertEqual((item['kind'], item['breeding_log_id'], item['related_date'], item['message']),
                         (KIND, 3, '2026-12-01', 'Check 3'))


class ScopeAndAccessTests(NotificationTestCase):
    def test_another_farms_notifications_are_invisible(self):
        other = make_tenant(name='Other farm')
        foreign = self._notify(9, 5, tenant=other)
        mine = self._notify(1, 5)
        self.assertEqual([item['id'] for item in self._list()['items']], [mine])
        self.assertEqual(self.client.patch(f'/api/v1/notifications/{foreign}/read', headers=self.headers).status_code, 404)
        result = self.client.patch('/api/v1/notifications/read-all', headers=self.headers).get_json()
        self.assertEqual(result['marked_read'], 1)

    def test_staff_with_neither_the_breeding_nor_the_herd_page_are_refused(self):
        hand_headers = self.get_auth_headers(role=Role.FARM_HAND)
        self.auth_user.page_access = ['production']
        db.session.commit()
        self.assertEqual(self.client.get('/api/v1/notifications', headers=hand_headers).status_code, 403)
        self.assertEqual(self.client.patch('/api/v1/notifications/read-all', headers=hand_headers).status_code, 403)


class LanguageTests(NotificationTestCase):
    def test_english_unless_the_user_has_kiswahili(self):
        self._notify(1, 1)
        self.assertEqual(user_language(self.owner), 'en')  # no language is stored for users yet
        self.assertEqual(self._list()['items'][0]['message'], 'Check 1')
        self.owner.language = 'sw'  # As if the setting existed.
        body = NotificationService.list_for(self.tenant.id, self.owner, 1, 20)
        self.assertEqual((body['language'], body['items'][0]['message']), ('sw', 'Kagua 1'))
        self.assertEqual(user_language(SimpleNamespace(language='fr')), 'en')
        notification = Notification.query.one()
        email = NotificationService.email_for(notification, SimpleNamespace(email='a@example.com', language='sw'))
        self.assertEqual((email.subject, email.text), ('Maziwa Smart: Wakati wa kupima mimba', 'Kagua 1'))


class EmailTests(NotificationTestCase):
    def test_queueing_does_not_wait_for_a_result_store(self):
        # Production has no Redis: waiting for one held the daily job about 19 seconds per recipient.
        self.assertTrue(_email_task().ignore_result)

    def test_one_email_per_recipient_with_an_address_and_none_for_a_duplicate(self):
        self.get_auth_headers(role=Role.FARM_HAND)  # no breeding page: not a recipient
        no_email = make_user(tenant=self.tenant, username='supervisor', role=Role.FARM_SUPERVISOR)
        no_email.email = None
        make_user(tenant=self.tenant, username='gone', role=Role.FARM_ADMIN).is_active = False
        make_user(tenant=make_tenant(name='Other farm'), username='stranger', role=Role.FARMER)
        db.session.commit()

        self._notify(1, 1)
        sent_to = sorted(call.args[0]['to'] for call in self.delay.call_args_list)
        self.assertEqual(sent_to, sorted([self.owner.email, self.vet.email]))
        message = self.delay.call_args_list[0].args[0]
        self.assertEqual((message['subject'], message['text']), ('Maziwa Smart: Pregnancy check due', 'Check 1'))

        duplicate = NotificationService.create_once(
            tenant_id=self.tenant.id, kind=KIND, subject_id=1, due_date=date(2026, 12, 1),
            message_en='Check 1', message_sw='Kagua 1',
        )
        self.assertIsNone(duplicate)
        self.assertEqual(self.delay.call_count, 2)

    def test_an_email_failure_never_blocks_the_notification(self):
        self.delay.side_effect = ConnectionError('broker down')
        new_id = NotificationService.create_once(
            tenant_id=self.tenant.id, kind=KIND, subject_id=7, due_date=date(2026, 12, 1),
            message_en='Check 7', message_sw='Kagua 7',
        )
        self.assertIsNotNone(new_id)
        self.assertEqual(Notification.query.count(), 1)
        self.assertEqual(self.delay.call_count, 2)  # each recipient tried; none of the failures raised
