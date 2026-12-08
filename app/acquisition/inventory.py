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

Only a known user's console is listened to once accounts exist: on a public shop an
anonymous caller would otherwise write the inventory, and through it the wanted feed.
Each report is capped at MAX_REPORT_IDS ids per list, and the task keeps only ids
titledb knows. A user has at most one report waiting: a newer one replaces it, and
the task runs one at a time, so reports are applied in the order they were made.
"""
import datetime
import hashlib
import json
import logging
import sqlite3
import threading
import time

from flask import request
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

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

# The largest real Sphaira list is about 2,000 ids; anything past this is not a console.
MAX_REPORT_IDS = 5000

# The enqueue runs on the catalogue's request thread: it waits this long (ms) for the
# write lock, then gives up rather than stall Sphaira's page. The next page sends the
# same report again.
ENQUEUE_BUSY_TIMEOUT_MS = 250
# What db.py sets on every connection, restored before the connection goes back.
_DEFAULT_BUSY_TIMEOUT_MS = 30000


def _ids_of(values, kind):
    """The well-formed ids of one kind from a caller-supplied list, sorted and unique."""
    ids = set()
    for value in values or ():
        try:
            app_id = normalize_app_id(value)
            if app_kind(app_id) != kind:
                continue
        except InvalidAppId:
            continue
        ids.add(app_id)
    return sorted(ids)


def _capped(ids, what):
    """At most MAX_REPORT_IDS of a sorted id list, logging what is dropped."""
    if ids is None or len(ids) <= MAX_REPORT_IDS:
        return ids
    logger.warning(f'Inventory report: {len(ids)} {what} ids, keeping the first '
                   f'{MAX_REPORT_IDS} and ignoring the rest')
    return ids[:MAX_REPORT_IDS]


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


def _digest(payload):
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def _is_repeat(digest):
    """True if this exact report was enqueued within REPEAT_WINDOW."""
    with _recent_lock:
        return _recent.get(digest, 0) > time.monotonic()


def _remember(digest):
    """Note a report as enqueued. Only called once the enqueue has succeeded."""
    now = time.monotonic()
    with _recent_lock:
        if len(_recent) >= _REPEAT_MAX:
            for stale in [k for k, expiry in _recent.items() if expiry <= now]:
                del _recent[stale]
            if len(_recent) >= _REPEAT_MAX:
                _recent.clear()
        _recent[digest] = now + REPEAT_WINDOW


def _merge(older, newer):
    """A waiting report updated with a newer one: its titles, and its DLC if it sent any."""
    merged = dict(newer)
    if merged.get('dlc_ids') is None:
        merged['dlc_ids'] = older.get('dlc_ids')
    return merged


def enqueue_report(payload, busy_timeout_ms=ENQUEUE_BUSY_TIMEOUT_MS):
    """Queue a report, replacing the one this user already has waiting.

    Returns True once queued. Waits at most `busy_timeout_ms` for the write lock and
    returns False if it is held longer: the catalogue must not stall on it.
    """
    import tasks as tasks_mod

    connection = db.engine.raw_connection()
    try:
        cursor = connection.cursor()
        cursor.execute(f'PRAGMA busy_timeout = {int(busy_timeout_ms)}')
        try:
            cursor.execute('BEGIN IMMEDIATE')
            row = cursor.execute(
                "SELECT id, input_json FROM tasks WHERE task_name = ? AND status = 'pending' "
                "AND json_extract(input_json, '$.user_id') IS ? ORDER BY id LIMIT 1",
                (RECORD_TASK, payload['user_id'])).fetchone()
            if row is not None:
                payload = _merge(json.loads(row[1]), payload)
                cursor.execute('UPDATE tasks SET input_json = ?, input_hash = ? WHERE id = ?',
                               (json.dumps(payload, sort_keys=True),
                                tasks_mod.compute_input_hash(payload), row[0]))
            else:
                now = datetime.datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')
                cursor.execute(
                    "INSERT INTO tasks (task_name, status, completion_pct, input_json, "
                    "input_hash, created_at) VALUES (?, 'pending', 0, ?, ?, ?)",
                    (RECORD_TASK, json.dumps(payload, sort_keys=True),
                     tasks_mod.compute_input_hash(payload), now))
            connection.commit()
            return True
        except sqlite3.OperationalError as e:
            connection.rollback()
            if 'locked' not in str(e) and 'busy' not in str(e):
                raise
            logger.info('Skipped a console inventory report: the database is busy')
            return False
        finally:
            cursor.execute(f'PRAGMA busy_timeout = {_DEFAULT_BUSY_TIMEOUT_MS}')
    finally:
        connection.close()


def note_apps_query(ctx, owned, app_type, filter):
    """Enqueue `record_inventory` if this `apps` query is Sphaira reporting an inventory.

    Called from `Query.apps` before it resolves. Never raises and never writes the
    inventory itself: the catalogue must keep working whatever happens here. The
    enqueue gives up after ENQUEUE_BUSY_TIMEOUT_MS rather than hold the page up.

    A response served from the GraphQL ETag cache never reaches a resolver, so it is
    not seen here. Sphaira does not send If-None-Match, and a 304 could only answer
    the very same variables a 200 already answered, whose report was recorded then.
    """
    try:
        if not request.headers.get('User-Agent', '').startswith(SPHAIRA_USER_AGENT):
            return
        if not getattr(ctx, 'can_shop', False):
            return
        user = getattr(ctx, 'user', None)
        if user is None:
            from auth import admin_account_created
            if admin_account_created():
                return  # anonymous on a public shop: not anyone's console
        report = inventory_from_apps_query(owned, app_type, filter)
        if report is None:
            return
        report = {'title_ids': _capped(report['title_ids'], 'title'),
                  'dlc_ids': _capped(report['dlc_ids'], 'DLC')}
        payload = {'user_id': user.id if user is not None else None, **report}
        digest = _digest(payload)
        if _is_repeat(digest):
            return
        if enqueue_report(payload):
            _remember(digest)
    except Exception:
        logger.exception('Could not queue the console inventory report')


def replace_inventory(user_id, kind, app_ids, now=None):
    """Make the user's recorded ids of this kind exactly `app_ids`.

    Ids still present keep their `first_seen_at`; the rest are dropped and new ones added.
    Adding is an insert that ignores a row someone else added meanwhile, which the unique
    index on (user, kind, app id) would otherwise refuse. The caller commits.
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
        db.session.execute(sqlite_insert(ConsoleInventory).values(
            user_id=user_id, app_id=app_id, kind=kind, first_seen_at=now,
            last_seen_at=now).on_conflict_do_nothing())


def _known_to_titledb(ids):
    """The ids titledb knows, or all of them while titledb is unavailable."""
    if not ids:
        return ids
    from .wanted import TitleDBUnavailable, known_app_ids
    try:
        known = known_app_ids(ids)
    except TitleDBUnavailable:
        return ids
    kept = [app_id for app_id in ids if app_id in known]
    if len(kept) < len(ids):
        logger.info(f'Inventory report: ignoring {len(ids) - len(kept)} id(s) '
                    'TitleDB does not know')
    return kept


def record_inventory(user_id, title_ids, dlc_ids=None):
    """Store one inventory report: title ids always, DLC ids when the report has them.

    Input comes from the task queue, which an admin can also fill by hand, so it is
    validated again here rather than trusted: ids are well-formed, of the right kind,
    capped, and known to titledb when it is available.
    """
    if user_id is None:
        from auth import admin_account_created
        if admin_account_created():
            logger.info('Dropping an anonymous inventory report: accounts exist')
            return
    elif db.session.get(User, user_id) is None:
        logger.info(f'Dropping an inventory report for user {user_id}, who no longer exists')
        return
    now = datetime.datetime.utcnow()
    title_ids = _known_to_titledb(_capped(_ids_of(title_ids, KIND_BASE), 'title'))
    replace_inventory(user_id, KIND_BASE, title_ids, now)
    if dlc_ids is not None:
        dlc_ids = _known_to_titledb(_capped(_ids_of(dlc_ids, KIND_DLC), 'DLC'))
        replace_inventory(user_id, KIND_DLC, dlc_ids, now)
    db.session.commit()
