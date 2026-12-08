"""Content id arithmetic.

A Switch content id is 16 hex digits. The base game's id ends in `000`, its update's
in `800`, and each DLC takes the next block of 0x1000 above the game, numbered in the
last three digits - so every id names its own kind and its base game, without a
titledb lookup. This is the one place that arithmetic lives.
"""
import re

KIND_BASE = 'base'
KIND_UPDATE = 'update'
KIND_DLC = 'dlc'
KINDS = (KIND_BASE, KIND_UPDATE, KIND_DLC)

_APP_ID = re.compile(r'^[0-9A-F]{16}$')


class InvalidAppId(ValueError):
    """Not a 16-hex-digit content id, or one with no base game below it."""


def normalize_app_id(value):
    """The id uppercased, or InvalidAppId if it is not 16 hex digits."""
    if not isinstance(value, str):
        raise InvalidAppId(f'Expected a 16-hex-digit id, got {value!r}.')
    app_id = value.strip().upper()
    if not _APP_ID.match(app_id):
        raise InvalidAppId(f'{value!r} is not a 16-hex-digit id.')
    return app_id


def app_kind(app_id):
    """`base`, `update` or `dlc`, read off the last three digits."""
    app_id = normalize_app_id(app_id)
    suffix = app_id[-3:]
    if suffix == '000':
        return KIND_BASE
    if suffix == '800':
        return KIND_UPDATE
    return KIND_DLC


def base_id(app_id):
    """The id of the base game an app belongs to."""
    app_id = normalize_app_id(app_id)
    kind = app_kind(app_id)
    if kind == KIND_BASE:
        return app_id
    if kind == KIND_UPDATE:
        return app_id[:-3] + '000'
    base = (int(app_id, 16) & ~0xFFF) - 0x1000
    if base < 0:
        raise InvalidAppId(f'{app_id} has no base game below it.')
    return f'{base:016X}'


def update_id(app_id):
    """The update id of the game an app belongs to."""
    return base_id(app_id)[:-3] + '800'


def parse_app_id(value):
    """(app id, kind, base id) for a caller-supplied id, or InvalidAppId."""
    app_id = normalize_app_id(value)
    return app_id, app_kind(app_id), base_id(app_id)
