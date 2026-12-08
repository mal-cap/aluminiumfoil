"""Content id arithmetic.

A Switch content id is 16 hex digits, and its low 13 bits name its kind:

- a base game is aligned to 0x2000, so they are `0x0000`;
- its update is the base + 0x800, so they are `0x0800`;
- its DLC are the base + 0x1000 + an index from 1 to 0xFFF, so bit 12 is set and the
  index is not 0. A DLC index of 0x800 or above still ends in `800` or more, which is
  why the last three digits alone cannot tell a DLC from an update.

So every id names its own kind and its base game, without a titledb lookup. This is
the one place that arithmetic lives (the JS copies in `title_requests.js` and
`requests.html` mirror `app_kind`).
"""
import re

KIND_BASE = 'base'
KIND_UPDATE = 'update'
KIND_DLC = 'dlc'
KINDS = (KIND_BASE, KIND_UPDATE, KIND_DLC)

_APP_ID = re.compile(r'^[0-9A-F]{16}$')


class InvalidAppId(ValueError):
    """Not a 16-hex-digit content id, or not the id of a game, an update or a DLC."""


def normalize_app_id(value):
    """The id uppercased, or InvalidAppId if it is not 16 hex digits."""
    if not isinstance(value, str):
        raise InvalidAppId(f'Expected a 16-hex-digit id, got {value!r}.')
    app_id = value.strip().upper()
    if not _APP_ID.match(app_id):
        raise InvalidAppId(f'{value!r} is not a 16-hex-digit id.')
    return app_id


_KIND_MASK = 0x1FFF
_DLC_BIT = 0x1000
_UPDATE_LOW = 0x800


def app_kind(app_id):
    """`base`, `update` or `dlc`, read off the low 13 bits. InvalidAppId for anything else."""
    app_id = normalize_app_id(app_id)
    low = int(app_id, 16) & _KIND_MASK
    if low == 0:
        return KIND_BASE
    if low == _UPDATE_LOW:
        return KIND_UPDATE
    if low & _DLC_BIT and low & 0xFFF:
        return KIND_DLC
    raise InvalidAppId(f'{app_id} is not a base game, update or DLC id.')


def base_id(app_id):
    """The id of the base game an app belongs to."""
    app_id = normalize_app_id(app_id)
    app_kind(app_id)
    return f'{int(app_id, 16) & ~_KIND_MASK:016X}'


def update_id(app_id):
    """The update id of the game an app belongs to."""
    return base_id(app_id)[:-3] + '800'


def parse_app_id(value):
    """(app id, kind, base id) for a caller-supplied id, or InvalidAppId."""
    app_id = normalize_app_id(value)
    return app_id, app_kind(app_id), base_id(app_id)
