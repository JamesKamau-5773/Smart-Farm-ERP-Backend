"""Email goes out synchronously unless a worker is explicitly configured (EMAIL_DELIVERY=celery)."""
from unittest import mock

from app.services.email_sender import EMAIL_DELIVERY_CELERY, EMAIL_DELIVERY_SYNC, EmailMessage, dispatch_email
from tests.base import BaseTestCase

MESSAGE = EmailMessage(to='farmer@example.test', subject='Reset your password', text='Open the link.', html='<p>Open</p>')


class EmailDeliveryTestCase(BaseTestCase):

    def setUp(self):
        super().setUp()
        self.app.config.update(RESEND_API_KEY='re_test', EMAIL_FROM='Maziwa <no-reply@example.test>')

    def test_default_is_synchronous(self):
        self.assertEqual(self.app.config['EMAIL_DELIVERY'], EMAIL_DELIVERY_SYNC)
        with mock.patch('app.services.email_sender.ResendEmailSender.send') as send, \
                mock.patch('app.tasks.notification_tasks.send_email_task.delay') as enqueue:
            dispatch_email(MESSAGE)
        send.assert_called_once_with(MESSAGE)
        enqueue.assert_not_called()

    def test_celery_mode_queues_the_message(self):
        self.app.config['EMAIL_DELIVERY'] = EMAIL_DELIVERY_CELERY
        with mock.patch('app.services.email_sender.ResendEmailSender.send') as send, \
                mock.patch('app.tasks.notification_tasks.send_email_task.delay') as enqueue:
            dispatch_email(MESSAGE)
        enqueue.assert_called_once()
        self.assertEqual(enqueue.call_args.args[0]['subject'], 'Reset your password')
        send.assert_not_called()

    def test_celery_mode_falls_back_to_synchronous_when_queueing_fails(self):
        self.app.config['EMAIL_DELIVERY'] = EMAIL_DELIVERY_CELERY
        with mock.patch('app.services.email_sender.ResendEmailSender.send') as send, \
                mock.patch('app.tasks.notification_tasks.send_email_task.delay', side_effect=ConnectionError('no broker')):
            dispatch_email(MESSAGE)
        send.assert_called_once_with(MESSAGE)

    def test_production_default_no_longer_queues(self):
        from config import Config

        # AUTH_EMAIL_ASYNC defaulted to queueing in production although no worker runs there.
        self.assertFalse(hasattr(Config, 'AUTH_EMAIL_ASYNC'))
        self.assertEqual(Config.EMAIL_DELIVERY, EMAIL_DELIVERY_SYNC)
