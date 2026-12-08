"""Tables for requests, the console inventory and the acquisition API key.

Keyed on 16-hex content ids rather than on `titles`/`apps` rows: those only exist for
titles the library owns, and the point of a request is that it may not.

The migrations `af01a2b3c4d5_add_requests_and_inventory` and
`af02b3c4d5e6_unique_console_inventory` create exactly these, and have to keep doing
so: a fresh install builds the schema with create_all, an existing one with the
migrations, and both must end up identical.
"""
import datetime

from db import db


def _utcnow():
    return datetime.datetime.utcnow()


class TitleRequest(db.Model):
    """Someone asked for a game, an update or a DLC.

    Fulfilment is not stored: a request is satisfied while the library owns its app at
    `min_version` or above, so nothing goes stale when a file is removed, and asking for
    a newer update later is just another request. `status` only records what an admin
    decided: `open`, or `denied`.
    """
    __tablename__ = 'title_request'

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='CASCADE'),
                        nullable=True)
    app_id = db.Column(db.String(16), nullable=False)
    kind = db.Column(db.String(8), nullable=False)
    min_version = db.Column(db.Integer, nullable=True)
    status = db.Column(db.String(8), nullable=False, default='open')
    note = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=_utcnow)
    updated_at = db.Column(db.DateTime, nullable=False, default=_utcnow, onupdate=_utcnow)

    user = db.relationship('User')

    # AUTOINCREMENT: ids are never reused, so (COUNT, MAX(id)) is a change fingerprint.
    __table_args__ = (
        db.Index('ix_title_request_app_id', 'app_id'),
        {'sqlite_autoincrement': True},
    )


class ConsoleInventory(db.Model):
    """One id a user's console reported installed: a base title or a DLC.

    Replaced wholesale per (user, kind) whenever the console sends that list again.
    `first_seen_at` survives the replacement for ids still present, which is what keeps
    a wanted item's `since` stable from one connect to the next.

    An id is recorded once per (user, kind). SQLite treats NULLs as distinct, so the
    no-user inventory (auth off) has a partial unique index of its own.
    """
    __tablename__ = 'console_inventory'

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='CASCADE'),
                        nullable=True)
    app_id = db.Column(db.String(16), nullable=False)
    kind = db.Column(db.String(8), nullable=False)
    first_seen_at = db.Column(db.DateTime, nullable=False, default=_utcnow)
    last_seen_at = db.Column(db.DateTime, nullable=False, default=_utcnow)

    user = db.relationship('User')

    __table_args__ = (
        db.Index('ix_console_inventory_user_kind', 'user_id', 'kind'),
        db.Index('uq_console_inventory_user_kind_app', 'user_id', 'kind', 'app_id',
                 unique=True),
        db.Index('uq_console_inventory_anonymous_kind_app', 'kind', 'app_id', unique=True,
                 sqlite_where=db.text('user_id IS NULL')),
        {'sqlite_autoincrement': True},
    )


class ApiKey(db.Model):
    """The acquisition API key, stored as a SHA-256 digest.

    The key is 256 random bits, so a plain digest is enough: there is nothing for a
    slow hash to protect against. `hint` is its last four characters, to tell keys
    apart in the settings page without storing the key.
    """
    __tablename__ = 'api_key'

    id = db.Column(db.Integer, primary_key=True)
    key_hash = db.Column(db.String(64), nullable=False, unique=True)
    hint = db.Column(db.String(8), nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=_utcnow)
