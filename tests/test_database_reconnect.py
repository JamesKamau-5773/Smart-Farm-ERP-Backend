"""A pooled connection the database closed while idle (Neon does this) must not fail a request."""
from sqlalchemy import create_engine, text

from app import db
from tests.base import BaseTestCase


class DatabaseReconnectTestCase(BaseTestCase):
    def close_idle_connections(self):
        """Closes the app's pooled connection from the server's side, as Neon does; returns its pid."""
        pid = db.session.execute(text('SELECT pg_backend_pid()')).scalar()
        db.session.remove()  # back to the pool, idle
        other = create_engine(db.engine.url)
        try:
            with other.connect() as connection:
                connection.execute(text('SELECT pg_terminate_backend(:pid, 5000)'), {'pid': pid})
        finally:
            other.dispose()
        return pid

    def test_the_first_request_after_an_idle_spell_still_succeeds(self):
        @self.app.route('/api/test-database-read')
        def database_read():
            return {'pid': db.session.execute(text('SELECT pg_backend_pid()')).scalar()}

        closed_pid = self.close_idle_connections()

        response = self.client.get('/api/test-database-read')

        self.assertEqual(response.status_code, 200, response.get_json())
        # The query ran on a fresh connection, not on the one the server closed.
        self.assertNotEqual(response.get_json()['pid'], closed_pid)

    def test_the_engine_takes_its_pool_settings_from_config(self):
        pool = db.engine.pool

        self.assertTrue(self.app.config['DATABASE_POOL_PRE_PING'])
        self.assertEqual(self.app.config['DATABASE_POOL_RECYCLE_SECONDS'], 240)
        self.assertIs(pool._pre_ping, self.app.config['DATABASE_POOL_PRE_PING'])
        self.assertEqual(pool._recycle, self.app.config['DATABASE_POOL_RECYCLE_SECONDS'])
