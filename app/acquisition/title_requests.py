"""Creating, denying and listing requests.

Anyone with shop access may ask for content, and every request is wanted at once (D3):
there is no approval step, only an admin's veto. A request is never closed - the
library owning what it asked for is what makes it done, which `request_state` reads.

The veto sticks: a denied row is kept as the record of the denial, the requester can
neither re-request nor delete it, and only an admin can reopen it (by requesting it)
or remove it. Requests are bounded: ids titledb does not know are refused while it is
available, and a non-admin may have at most `acquisition.max_open_requests` open
requests the library does not satisfy yet.
"""
from sqlalchemy import or_, text

from db import db
from .ids import KIND_UPDATE, InvalidAppId, base_id, parse_app_id, update_id
from .models import TitleRequest
from .settings import max_open_requests
from .wanted import (
    STATUS_DENIED, STATUS_OPEN, TitleDBUnavailable, catalog_for, iso, known_app_ids,
    owned_versions_for, request_satisfied, titledb_imported_at,
)

MAX_NOTE = 500
# Switch versions are u32.
MAX_VERSION = 0xFFFFFFFF

STATE_WANTED = 'wanted'
STATE_OWNED = 'owned'
STATE_DENIED = 'denied'


class RequestError(Exception):
    """A request that cannot be made, with the HTTP status that says why."""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.message = message
        self.status = status


def _owned_by(query, user_id):
    if user_id is None:
        return query.filter(TitleRequest.user_id.is_(None))
    return query.filter(TitleRequest.user_id == user_id)


def latest_update_version(base):
    """The newest update titledb knows for a game, or None. Raises TitleDBUnavailable."""
    if titledb_imported_at() is None:
        raise TitleDBUnavailable()
    return catalog_for([base], []).latest_update.get(base)


def create_request(user, app_id, min_version=None, note=None, is_admin=False):
    """Ask for an app on behalf of `user` (None while auth is off).

    Returns (request, created). Asking again for something already asked for and not
    yet owned returns that request; asking again for an update once the library holds
    the version asked for makes a new one, for whatever is newest now.
    """
    try:
        app_id, kind, base = parse_app_id(app_id)
    except InvalidAppId as e:
        raise RequestError(str(e))

    if kind == KIND_UPDATE:
        if min_version is None:
            try:
                min_version = latest_update_version(base)
            except TitleDBUnavailable:
                raise RequestError('TitleDB is unavailable, so the latest update is '
                                   'unknown. Try again later.', status=503)
            if not min_version:
                raise RequestError(f'TitleDB knows no update for {base}.')
        elif isinstance(min_version, bool) or not isinstance(min_version, int) \
                or not 1 <= min_version <= MAX_VERSION:
            raise RequestError(f'min_version must be an integer from 1 to {MAX_VERSION}.')
    else:
        min_version = None

    _check_known(app_id, kind, base)

    if note is not None:
        if not isinstance(note, str):
            raise RequestError('note must be a string.')
        note = note.strip()[:MAX_NOTE] or None

    user_id = user.id if user is not None else None
    owned = owned_versions_for([app_id]).get(app_id)
    existing = _owned_by(TitleRequest.query.filter_by(app_id=app_id), user_id) \
        .order_by(TitleRequest.id.desc()).all()

    for row in existing:
        if row.status == STATUS_DENIED:
            if not is_admin:
                raise RequestError('An admin has denied this request.', status=409)
            row.status = STATUS_OPEN
            row.min_version = min_version
            db.session.commit()
            return row, False
        if not request_satisfied(row.kind, row.min_version, owned, min_version):
            if (min_version or 0) > (row.min_version or 0):
                row.min_version = min_version
                db.session.commit()
            return row, False

    if request_satisfied(kind, min_version, owned):
        raise RequestError('The library already has this.', status=409)

    if not is_admin and user_id is not None:
        limit = max_open_requests()
        if limit and open_request_count(user_id) >= limit:
            raise RequestError(f'You already have {limit} open requests. Wait for some '
                               'to be fulfilled, or withdraw some.', status=429)

    row = TitleRequest(user_id=user_id, app_id=app_id, kind=kind, min_version=min_version,
                       status=STATUS_OPEN, note=note)
    db.session.add(row)
    db.session.commit()
    return row, True


def _check_known(app_id, kind, base):
    """Refuse an id titledb does not know, when it is available to ask."""
    try:
        known = known_app_ids({app_id, base})
    except TitleDBUnavailable:
        return
    # An update is known through its game: titledb lists versions per base id.
    if (base if kind == KIND_UPDATE else app_id) not in known:
        raise RequestError(f'TitleDB does not know {app_id}.')


def open_request_count(user_id):
    """How many of a user's open requests the library does not satisfy yet."""
    rows = TitleRequest.query.filter_by(user_id=user_id, status=STATUS_OPEN).all()
    owned = owned_versions_for({row.app_id for row in rows})
    return sum(1 for row in rows
               if not request_satisfied(row.kind, row.min_version, owned.get(row.app_id)))


def deny_request(request_id):
    row = db.session.get(TitleRequest, request_id)
    if row is None:
        raise RequestError('No such request.', status=404)
    row.status = STATUS_DENIED
    db.session.commit()
    return row


def delete_request(request_id, user=None, is_admin=False):
    """Delete a request: an admin's call, or its own requester withdrawing it.

    A denied request is the record of an admin's decision, so only an admin can delete
    it: were its requester able to, they could ask again and undo the denial.
    """
    row = db.session.get(TitleRequest, request_id)
    if row is None:
        raise RequestError('No such request.', status=404)
    if not is_admin and (user is None or row.user_id != user.id):
        raise RequestError('Only an admin or the requester can delete a request.', status=403)
    if not is_admin and row.status == STATUS_DENIED:
        raise RequestError('An admin has denied this request; only an admin can remove it.',
                           status=403)
    db.session.delete(row)
    db.session.commit()


def request_state(row, owned_version, latest=None):
    if row.status == STATUS_DENIED:
        return STATE_DENIED
    if request_satisfied(row.kind, row.min_version, owned_version, latest):
        return STATE_OWNED
    return STATE_WANTED


def describe_requests(rows, user=None, is_admin=False):
    """Requests as the UI shows them: names, state and what the viewer may do."""
    app_ids = {row.app_id for row in rows}
    owned = owned_versions_for(app_ids)
    names, latest = {}, {}
    if titledb_imported_at() is not None:
        catalog = catalog_for({base_id(a) for a in app_ids}, app_ids)
        names, latest = catalog.names, catalog.latest_update
    out = []
    for row in rows:
        base = base_id(row.app_id)
        mine = user is not None and row.user_id == user.id
        out.append({
            'id': row.id,
            'app_id': row.app_id,
            'base_id': base,
            'kind': row.kind,
            'name': names.get(base),
            'content_name': names.get(row.app_id) if row.app_id != base else None,
            'min_version': row.min_version,
            'owned_version': owned.get(row.app_id),
            'status': row.status,
            'state': request_state(row, owned.get(row.app_id),
                                   latest.get(base) if row.kind == KIND_UPDATE else None),
            'user': row.user.user if row.user else None,
            'note': row.note,
            'created_at': iso(row.created_at),
            'mine': mine,
            'can_deny': is_admin and row.status != STATUS_DENIED,
            'can_delete': is_admin or (mine and row.status != STATUS_DENIED),
        })
    return out


def all_requests(user_id=None):
    """Every request, newest first; only one user's when `user_id` is given."""
    query = TitleRequest.query
    if user_id is not None:
        query = query.filter_by(user_id=user_id)
    return query.order_by(TitleRequest.created_at.desc(), TitleRequest.id.desc()).all()


def dlc_id_range(base):
    """The first and last DLC id a game can have: the block of 0x1000 above it."""
    first = int(base, 16) + 0x1000
    return f'{first + 1:016X}', f'{first + 0xFFF:016X}'


def requests_for_title(base):
    """Every request for a game, its update or its DLC, oldest first."""
    first, last = dlc_id_range(base)
    return (TitleRequest.query
            .filter(or_(TitleRequest.app_id.in_([base, update_id(base)]),
                        TitleRequest.app_id.between(first, last)))
            .order_by(TitleRequest.id).all())


def known_dlc(base):
    """Every DLC titledb lists for a game, as {app id: name}."""
    rows = db.session.execute(text(
        "SELECT DISTINCT upper(c.app_id), t.name FROM titledb.cnmts c "
        "LEFT JOIN titledb.titles t ON t.id = upper(c.app_id) "
        "WHERE c.other_application_id = :base AND c.title_type = 130"),
        {'base': base.lower()})
    return {app_id: name for app_id, name in rows}


def title_overview(base, wanted_items, user=None, is_admin=False):
    """What the title page shows about requests for one game.

    `wanted_items` is the current wanted list, or None while titledb is unavailable -
    in which case only the requests themselves are known.
    """
    upd = update_id(base)
    first, last = dlc_id_range(base)
    mine = lambda app_id: app_id in (base, upd) or first <= app_id <= last  # noqa: E731
    overview = {
        'base_id': base,
        'update_id': upd,
        'titledb_available': wanted_items is not None,
        'requests': describe_requests(requests_for_title(base), user, is_admin),
        'wanted': {},
        'dlc': [],
        'latest_update': None,
    }
    if wanted_items is None:
        return overview

    overview['wanted'] = {item['app_id']: {'min_version': item['min_version'],
                                           'sources': item['sources']}
                          for item in wanted_items if mine(item['app_id'])}
    dlc = known_dlc(base)
    owned = owned_versions_for(set(dlc) | {base, upd})
    overview['dlc'] = [{'app_id': app_id, 'name': dlc[app_id],
                        'owned': app_id in owned} for app_id in sorted(dlc)]
    overview['latest_update'] = catalog_for([base], []).latest_update.get(base)
    overview['owned_base'] = base in owned
    overview['owned_update_version'] = owned.get(upd)
    return overview
