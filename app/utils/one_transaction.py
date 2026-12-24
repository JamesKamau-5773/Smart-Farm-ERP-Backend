"""Runs services that commit by themselves as one transaction: all of their work is saved, or none."""
from __future__ import annotations

from contextlib import contextmanager

from flask_sqlalchemy.session import Session

from app import db


class _JoinedSession(Session):
    """A session on a connection whose transaction someone else owns."""

    def get_bind(self, *args, **kwargs):
        return self.bind


@contextmanager
def one_transaction():
    """Inside, ``db.session.commit()`` and ``rollback()`` end a savepoint of the surrounding session's
    transaction. The caller commits that transaction after the block, or rolls it back if it raised.

    Objects loaded inside belong to the block: keep ids, not objects, for use after it.
    """
    surrounding = db.session()
    surrounding.flush()
    # Nobody else can change these rows before the real commit, so a step's end needs no reloading.
    joined = _JoinedSession(db, bind=surrounding.connection(), join_transaction_mode='create_savepoint',
                            expire_on_commit=False)
    db.session.registry.set(joined)
    try:
        yield
        joined.commit()
    finally:
        joined.close()
        db.session.registry.set(surrounding)
        surrounding.expire_all()
