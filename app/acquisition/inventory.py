"""What each user's console has installed, as Sphaira reports it.

Sphaira never sends an inventory as such, but its console-aware shop tabs filter the
catalogue by what is installed, and those filters carry the lists:

- New games (the tab it opens on, so every connect):
  `apps(owned: true, appType: [BASE], filter: {appId: {notIn: <installed title ids>}})`
- the Updates tab's first pass:
  `apps(owned: true, appType: [UPDATE], filter: {titleId: {in: <installed title ids>}})`
- DLC: `apps(owned: true, appType: [DLC],
         filter: {titleId: {in: <installed title ids>}, appId: {notIn: <installed DLC ids>}})`

The Updates tab's second query, `appId: {in: [...]}`, lists only the updates the console
is behind on, so it is not an inventory and is left alone. Installed versions are never
sent, and there is no device identity: the Basic-auth user is the console.

The read path only spots these and enqueues `record_inventory`; the task does the write.
"""
import datetime
import hashlib
import json
import logging
import threading
import time

from flask import request

from db import db, User
from .ids import KIND_BASE, KIND_DLC, InvalidAppId, app_kind, normalize_app_id
from .models import ConsoleInventory

logger = logging.getLogger('main')

SPHAIRA_USER_AGENT = 'Sphaira/'
RECORD_TASK = 'record_inventory'

# Sphaira re-sends the same lists on every page and every sort change. An identical
# report from the same user within this window is not enqueued again: it would change
# nothing but `last_seen_at`, at the cost of a task row per page turn.
REPEAT_WINDOW = 600
_REPEAT_MAX = 256
_recent = {}
_recent_lock = threading.Lock()


def _ids_of(values, kind):
    """The well-formed ids of one kind from a caller-supplied list, sorted and unique."""
    ids = set()
    for value in values or ():
        try:
            app_id = normalize_app_id(value)
        except InvalidAppId:
            continue
        if app_kind(app_id) == kind:
            ids.add(app_id)
    return sorted(ids)


def _app_types(app_type):
    """The `appType` argument as a set of plain strings."""
    return {getattr(t, 'value', t) for t in (app_type or ())}


def inventory_from_apps_query(owned, app_type, filter):
    """The inventory an `apps` query carries, or None if it carries none.

    Returns `{'title_ids': [...], 'dlc_ids': [...] or None}`; `dlc_ids` is None when the
    query says nothing about DLC, which is different from saying none are installed.
    """
    if owned is not True or filter is None:
        return None
    types = _app_types(app_type)
    title_filter = getattr(filter, 'title_id', None)
    app_filter = getattr(filter, 'app_id', None)

    if title_filter is not None and title_filter.in_ is not None:
        title_ids = title_filter.in_
    elif types == {'BASE'} and app_filter is not None and app_filter.not_in is not None:
        title_ids = app_filter.not_in
    else:
        return None

    dlc_ids = None
    if (types == {'DLC'} and title_filter is not None and title_filter.in_ is not None
            and app_filter is not None and app_filter.not_in is not None):
        dlc_ids = _ids_of(app_filter.not_in, KIND_DLC)

    return {'title_ids': _ids_of(title_ids, KIND_BASE), 'dlc_ids': dlc_ids}


def _is_repeat(payload):
    """True if this exact report was enqueued recently; remembers it otherwise."""
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    now = time.monotonic()
    with _recent_lock:
        if _recent.get(digest, 0) > now:
            return True
        if len(_recent) >= _REPEAT_MAX:
            for stale in [k for k, expiry in _recent.items() if expiry <= now]:
                del _recent[stale]
            if len(_recent) >= _REPEAT_MAX:
                _recent.clear()
        _recent[digest] = now + REPEAT_WINDOW
    return False


def note_apps_query(ctx, owned, app_type, filter):
    """Enqueue `record_inventory` if this `apps` query is Sphaira reporting an inventory.

    Called from `Query.apps` before it resolves. Never raises and never writes the
    inventory itself: the catalogue must keep working whatever happens here.

    A response served from the GraphQL ETag cache never reaches a resolver, so it is
    not seen here. Sphaira does not send If-None-Match, and a 304 could only answer
    the very same variables a 200 already answered, whose report was recorded then.
    """
    try:
        if not request.headers.get('User-Agent', '').startswith(SPHAIRA_USER_AGENT):
            return
        if not getattr(ctx, 'can_shop', False):
            return
        report = inventory_from_apps_query(owned, app_type, filter)
        if report is None:
            return
        user = getattr(ctx, 'user', None)
        payload = {'user_id': user.id if user is not None else None, **report}
        if _is_repeat(payload):
            return
        import tasks as tasks_mod
        tasks_mod.enqueue_task(RECORD_TASK, payload)
    except Exception:
        logger.exception('Could not queue the console inventory report')


def replace_inventory(user_id, kind, app_ids, now=None):
    """Make the user's recorded ids of this kind exactly `app_ids`.

    Ids still present keep their `first_seen_at`; the rest are dropped and new ones added.
    The caller commits.
    """
    now = now or datetime.datetime.utcnow()
    wanted = set(app_ids)
    query = ConsoleInventory.query.filter(
        ConsoleInventory.user_id.is_(None) if user_id is None
        else ConsoleInventory.user_id == user_id,
        ConsoleInventory.kind == kind)
    for row in query.all():
        if row.app_id in wanted:
            row.last_seen_at = now
            wanted.discard(row.app_id)
        else:
            db.session.delete(row)
    for app_id in sorted(wanted):
        db.session.add(ConsoleInventory(user_id=user_id, app_id=app_id, kind=kind,
                                        first_seen_at=now, last_seen_at=now))


def record_inventory(user_id, title_ids, dlc_ids=None):
    """Store one inventory report: title ids always, DLC ids when the report has them.

    Input comes from the task queue, which an admin can also fill by hand, so it is
    validated again here rather than trusted.
    """
    if user_id is not None and db.session.get(User, user_id) is None:
        logger.info(f'Dropping an inventory report for user {user_id}, who no longer exists')
        return
    now = datetime.datetime.utcnow()
    replace_inventory(user_id, KIND_BASE, _ids_of(title_ids, KIND_BASE), now)
    if dlc_ids is not None:
        replace_inventory(user_id, KIND_DLC, _ids_of(dlc_ids, KIND_DLC), now)
    db.session.commit()
