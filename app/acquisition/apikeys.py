"""The acquisition API key: one at a time, shown once, stored as a digest."""
import hashlib
import hmac
import secrets

from db import db
from .models import ApiKey


def _digest(key):
    return hashlib.sha256(key.encode('utf-8')).hexdigest()


def generate_api_key():
    """Replace any existing key with a new one, and return it - the only time it is seen."""
    key = secrets.token_urlsafe(32)
    ApiKey.query.delete()
    db.session.add(ApiKey(key_hash=_digest(key), hint=key[-4:]))
    db.session.commit()
    return key


def revoke_api_key():
    ApiKey.query.delete()
    db.session.commit()


def verify_api_key(key):
    """Is this the current key?"""
    if not key:
        return False
    digest = _digest(key)
    row = ApiKey.query.filter_by(key_hash=digest).first()
    return row is not None and hmac.compare_digest(row.key_hash, digest)


def api_key_status():
    """What the settings page may show about the key: never the key itself."""
    row = ApiKey.query.first()
    if row is None:
        return {'configured': False, 'hint': None, 'created_at': None}
    return {'configured': True, 'hint': row.hint,
            'created_at': row.created_at.strftime('%Y-%m-%dT%H:%M:%SZ')}
