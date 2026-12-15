"""A pooled connection the database closed while idle (Neon does this) must not fail a request."""
from sqlalchemy import create_engine, text

from app import db
from tests.base import BaseTestCase


class DatabaseReconnectTestCase(BaseTestCase):
    def close_idle_connections(self):
        """Closes the app's pooled connections from the server's side, as Neon does."""
        pid = db.session.execute(text('SELECT pg_backend_pid()')).scalar()
        db.session.remove()  # back to the pool, idle
        other = create_engine(db.engine.url)
        try:
            with other.connect() as connection:
                connection.execute(text('SELECT pg_terminate_backend(:pid, 5000)'), {'pid': pid})
        finally:
            other.dispose()

    def test_the_first_request_after_an_idle_spell_still_succeeds(self):
        @self.app.route('/api/test-database-read')
        def database_read():
            return {'one': db.session.execute(text('SELECT 1')).scalar()}

        self.close_idle_connections()

        response = self.client.get('/api/test-database-read')

        self.assertEqual(response.status_code, 200, response.get_json())
        self.assertEqual(response.get_json(), {'one': 1})
