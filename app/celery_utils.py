try:
    from celery import Celery
except ModuleNotFoundError:
    Celery = None


class _FallbackCelery:
    class Task:
        def __call__(self, *args, **kwargs):
            raise RuntimeError('Celery is not installed in this environment.')

    def __init__(self):
        self.conf = {}
        self.Task = _FallbackCelery.Task

    def task(self, *args, **kwargs):
        def decorator(func):
            return func

        return decorator

    def send_task(self, *args, **kwargs):
        raise RuntimeError('Celery is not installed in this environment.')

def beat_settings(app) -> dict:
    """Periodic tasks for ``celery beat``, in farm time. Old-style names, like the rest of the
    Celery settings taken from the Flask config (Celery refuses a mix of old and new names)."""
    from celery.schedules import crontab

    from app.utils.clock import DEFAULT_FARM_TIMEZONE

    return {
        'CELERY_TIMEZONE': app.config.get('FARM_TIMEZONE', DEFAULT_FARM_TIMEZONE),
        'CELERYBEAT_SCHEDULE': {
            # Heat windows opening today and tomorrow (app/services/heat_alert_service.py).
            'heat-window-notifications': {
                'task': 'app.tasks.breeding_tasks.send_heat_window_notifications',
                'schedule': crontab(hour=6, minute=0),
            },
        },
    }


def make_celery(app):
    if Celery is None:
        return _FallbackCelery()

    celery = Celery(
        app.import_name,
        backend=app.config['CELERY_RESULT_BACKEND'],
        broker=app.config['CELERY_BROKER_URL']
    )
    celery.conf.update(app.config)
    celery.conf.update(beat_settings(app))

    class ContextTask(celery.Task):
        def __call__(self, *args, **kwargs):
            with app.app_context():
                return self.run(*args, **kwargs)

    celery.Task = ContextTask
    return celery
