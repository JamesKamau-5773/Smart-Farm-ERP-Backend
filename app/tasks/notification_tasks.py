from __future__ import annotations

from app import celery as celery_app
from app.services.email_sender import EmailMessage, deliver_email


# Nobody reads its result. Without ignore_result, queueing it where Redis is missing waits about 19 seconds
# for the result store, for every recipient.
@celery_app.task(bind=True, max_retries=3, default_retry_delay=30, ignore_result=True)
def send_email_task(self, message: dict) -> None:
    deliver_email(EmailMessage(**message))
