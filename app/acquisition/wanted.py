"""The wanted list: what the library should acquire now, and why.

`compute_wanted` is the whole policy, as a pure function of its inputs:

- every open request the library does not yet satisfy (D3: no approval step);
- for every game a console has installed, the newest update titledb knows, while the
  library holds none that recent (D2, switchable with `acquisition.auto_want_updates`);
- the same for every requested base game, under the same switch: a base release is
  usually the cartridge version, so the request is only met in full with its update.

Missing DLC of installed games is deliberately *not* wanted (D1): the title page offers
it with a one-click request instead.

`current_wanted` feeds it from the database and caches the result against a fingerprint
of everything it reads - requests, inventory, owned apps, the titledb import and the
setting - so a poll that finds nothing changed costs a few aggregate queries. As with the
GraphQL world hash, nothing has to remember to invalidate it.

While titledb is missing or being rebuilt the list is unknown rather than empty, and
`TitleDBUnavailable` says so: an empty list would tell a downloader to stop everything.
"""
import datetime
import hashlib
import json
import threading
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from sqlalchemy import text

from db import db
from .ids import KIND_BASE, KIND_DLC, KIND_UPDATE, base_id, update_id
from .models import ConsoleInventory, TitleRequest
from .settings import auto_want_updates

STATUS_OPEN = 'open'
STATUS_DENIED = 'denied'

# SQLite caps the variables in one statement; stay well under every build's limit.
_CHUNK = 500


class TitleDBUnavailable(Exception):
    """titledb is missing or being rebuilt, so what is wanted cannot be known."""


@dataclass(frozen=True)
class OpenRequest:
    request_id: int
    user: Optional[str]
    app_id: str
    kind: str
    min_version: Optional[int]
    created_at: datetime.datetime


@dataclass(frozen=True)
class InstalledTitle:
    user: Optional[str]
    base_id: str
    first_seen_at: datetime.datetime


@dataclass
class Catalog:
    """What titledb says about the ids involved."""
    latest_update: Dict[str, int] = field(default_factory=dict)  # base id -> version
    names: Dict[str, str] = field(default_factory=dict)          # any id -> name


def iso(moment):
    """A naive UTC datetime as the API spells it."""
    return moment.strftime('%Y-%m-%dT%H:%M:%SZ') if moment else None


def request_satisfied(kind, min_version, owned_version, latest=None):
    """Does the library hold what a request asked for?

    An update request is for being up to date: it needs the newer of the version it
    stored and `latest`, the newest update titledb knows now (when given).
    """
    if owned_version is None:
        return False
    if kind == KIND_UPDATE:
        return owned_version >= max(min_version or 0, latest or 0)
    return True


def compute_wanted(requests: List[OpenRequest], installed: List[InstalledTitle],
                   owned_versions: Dict[str, int], catalog: Catalog,
                   want_updates: bool = True) -> List[dict]:
    """The wanted items, one per app id, in the shape of the acquisition API."""
    entries = {}

    def entry(app_id, kind):
        return entries.setdefault(app_id, {'kind': kind, 'min_version': None,
                                           'since': [], 'requests': [], 'inventory': []})

    def want_newest_update(base, since, source):
        latest = catalog.latest_update.get(base)
        if not latest:
            return
        app_id = update_id(base)
        owned = owned_versions.get(app_id)
        if owned is not None and owned >= latest:
            return
        item = entry(app_id, KIND_UPDATE)
        item['min_version'] = max(item['min_version'] or 0, latest)
        item['since'].append(since)
        item['requests' if source['type'] == 'request' else 'inventory'].append(source)

    for req in requests:
        if want_updates and req.kind == KIND_BASE:
            # Wanted whether or not the base is owned yet: a base release that already
            # carries the newest update leaves the library owning it, and nothing more
            # is wanted.
            want_newest_update(req.app_id, req.created_at,
                               {'type': 'request', 'request_id': req.request_id,
                                'user': req.user})
        owned = owned_versions.get(req.app_id)
        # Whatever titledb knows now: a newer update than the one asked for is still
        # what the request is for, and the request stays wanted until it is owned.
        latest = (catalog.latest_update.get(base_id(req.app_id)) or 0
                  if req.kind == KIND_UPDATE else 0)
        if request_satisfied(req.kind, req.min_version, owned, latest):
            continue
        item = entry(req.app_id, req.kind)
        if req.kind == KIND_UPDATE:
            item['min_version'] = max(item['min_version'] or 0, req.min_version or 0, latest)
        item['since'].append(req.created_at)
        item['requests'].append({'type': 'request', 'request_id': req.request_id,
                                 'user': req.user})

    if want_updates:
        for title in installed:
            # Sphaira never sends installed versions, so there is none to report.
            want_newest_update(title.base_id, title.first_seen_at,
                               {'type': 'inventory', 'user': title.user,
                                'installed_version': None})

    items = []
    for app_id in sorted(entries):
        data = entries[app_id]
        base = base_id(app_id)
        requests_sources = sorted(data['requests'], key=lambda s: s['request_id'])
        inventory_sources = sorted(data['inventory'],
                                   key=lambda s: (s['user'] is None, s['user'] or ''))
        items.append({
            'key': app_id,
            'app_id': app_id,
            'base_id': base,
            'kind': data['kind'],
            'min_version': data['min_version'] if data['kind'] == KIND_UPDATE else None,
            'name': catalog.names.get(base),
            'content_name': catalog.names.get(app_id) if data['kind'] == KIND_DLC else None,
            'owned_version': owned_versions.get(app_id),
            'since': iso(min(data['since'])),
            'sources': requests_sources + inventory_sources,
        })
    return items


# --- Reading the inputs ---

def titledb_imported_at():
    """When titles.db was last imported, or None while it is missing or empty."""
    try:
        row = db.session.execute(text(
            "SELECT value FROM titledb.meta WHERE key = 'imported_at'")).first()
    except Exception:
        db.session.rollback()
        return None
    return row[0] if row else None


def _chunks(values):
    values = sorted(values)
    for start in range(0, len(values), _CHUNK):
        yield values[start:start + _CHUNK]


def _in_clause(column, values):
    names = [f'v{i}' for i in range(len(values))]
    return f"{column} IN ({', '.join(':' + n for n in names)})", dict(zip(names, values))


def owned_versions_for(app_ids):
    """{app id: highest owned version} for those of these ids the library owns."""
    owned = {}
    for chunk in _chunks(set(app_ids)):
        clause, params = _in_clause('app_id', chunk)
        rows = db.session.execute(text(
            f"SELECT app_id, MAX(CAST(app_version AS INTEGER)) FROM apps "
            f"WHERE owned = 1 AND {clause} GROUP BY app_id"), params)
        owned.update({app_id: int(version) for app_id, version in rows})
    return owned


def known_app_ids(app_ids):
    """Those of these ids titledb knows: as a title, a content meta, or a game with versions.

    Raises TitleDBUnavailable while titledb is missing, so a caller cannot mistake "no
    titledb" for "no such game".
    """
    if titledb_imported_at() is None:
        raise TitleDBUnavailable()
    known = set()
    for chunk in _chunks({a.upper() for a in app_ids}):
        clause, params = _in_clause('id', chunk)
        known.update(r[0] for r in db.session.execute(text(
            f"SELECT id FROM titledb.titles WHERE {clause}"), params))
        clause, params = _in_clause('title_id', chunk)
        known.update(r[0] for r in db.session.execute(text(
            f"SELECT DISTINCT title_id FROM titledb.versions WHERE {clause}"), params))
        # cnmts keeps titledb's lowercase ids.
        clause, params = _in_clause('app_id', [a.lower() for a in chunk])
        known.update(r[0].upper() for r in db.session.execute(text(
            f"SELECT DISTINCT app_id FROM titledb.cnmts WHERE {clause}"), params))
    return known


def catalog_for(base_ids, named_ids):
    """Latest update per base id and names for the given ids, from titledb."""
    catalog = Catalog()
    for chunk in _chunks(set(base_ids)):
        clause, params = _in_clause('title_id', chunk)
        rows = db.session.execute(text(
            f"SELECT title_id, MAX(version) FROM titledb.versions "
            f"WHERE {clause} AND version > 0 GROUP BY title_id"), params)
        catalog.latest_update.update({title_id: int(v) for title_id, v in rows})
    for chunk in _chunks(set(base_ids) | set(named_ids)):
        clause, params = _in_clause('id', chunk)
        rows = db.session.execute(text(
            f"SELECT id, name FROM titledb.titles WHERE {clause}"), params)
        catalog.names.update({title_id: name for title_id, name in rows if name})
    return catalog


def load_open_requests():
    rows = (TitleRequest.query.filter_by(status=STATUS_OPEN)
            .order_by(TitleRequest.id).all())
    return [OpenRequest(r.id, r.user.user if r.user else None, r.app_id, r.kind,
                        r.min_version, r.created_at) for r in rows]


def load_installed_titles():
    query = ConsoleInventory.query.filter_by(kind=KIND_BASE)
    from auth import admin_account_created
    if admin_account_created():
        # Recorded while auth was off, or before anonymous reports were refused: once
        # there are accounts, only a known user's console counts.
        query = query.filter(ConsoleInventory.user_id.isnot(None))
    rows = query.order_by(ConsoleInventory.id).all()
    return [InstalledTitle(r.user.user if r.user else None, r.app_id, r.first_seen_at)
            for r in rows]


def build_wanted():
    """Compute the wanted list from the database. Raises TitleDBUnavailable."""
    if titledb_imported_at() is None:
        raise TitleDBUnavailable()
    requests = load_open_requests()
    installed = load_installed_titles()
    want_updates = auto_want_updates()

    bases = {base_id(r.app_id) for r in requests}
    if want_updates:
        bases |= {t.base_id for t in installed}
    app_ids = {r.app_id for r in requests} | {update_id(b) for b in bases}
    catalog = catalog_for(bases, {r.app_id for r in requests if r.kind == KIND_DLC})
    return compute_wanted(requests, installed, owned_versions_for(app_ids), catalog,
                          want_updates)


# --- Caching ---

# Every input of build_wanted, summarised. Request and inventory ids are AUTOINCREMENT,
# so a delete-and-insert still moves MAX(id). `apps` is not, and its ids are reused, so
# what is owned there is hashed whole in `_owned_digest` instead.
_FINGERPRINT_SQL = """
SELECT * FROM
  (SELECT COUNT(*), COALESCE(MAX(id), 0), COALESCE(MAX(updated_at), ''),
          COALESCE(SUM(CASE WHEN status = 'open' THEN id ELSE 0 END), 0)
     FROM title_request),
  (SELECT COUNT(*), COALESCE(MAX(id), 0) FROM console_inventory),
  (SELECT COUNT(*), COALESCE(SUM(owned), 0), COALESCE(MAX(id), 0) FROM apps),
  (SELECT COUNT(*), COALESCE(MAX(id), 0), COALESCE(SUM(admin_access), 0) FROM "user")
"""


def _owned_digest():
    """A hash of every owned (app id, version): exactly what the library side feeds in.

    An aggregate such as SUM(owned * id) collides (owning rows {1, 4} instead of {2, 3}),
    and so would anything else short of the rows themselves. One scan of `apps` in
    primary-key order, which stays cheap next to build_wanted.
    """
    digest = hashlib.md5()
    rows = db.session.execute(text(
        "SELECT app_id, app_version FROM apps WHERE owned = 1 ORDER BY id"))
    for app_id, version in rows:
        digest.update(f'{app_id}:{version};'.encode())
    return digest.hexdigest()


def state_fingerprint(include_titledb=True):
    """A digest that changes whenever anything the wanted list depends on does."""
    row = db.session.execute(text(_FINGERPRINT_SQL)).first()
    parts = [str(value) for value in row]
    parts.append(_owned_digest())
    parts.append(str(auto_want_updates()))
    if include_titledb:
        parts.append(titledb_imported_at() or '')
    return hashlib.md5('|'.join(parts).encode()).hexdigest()


@dataclass(frozen=True)
class WantedList:
    items: List[dict]
    generated_at: str
    etag: str


_cache = {'fingerprint': None, 'value': None}
_cache_lock = threading.Lock()


def items_etag(items):
    payload = json.dumps(items, sort_keys=True, separators=(',', ':'))
    return hashlib.md5(payload.encode()).hexdigest()


def current_wanted():
    """The wanted list, recomputed only when an input changed. Raises TitleDBUnavailable."""
    if titledb_imported_at() is None:
        raise TitleDBUnavailable()
    fingerprint = state_fingerprint()
    with _cache_lock:
        if _cache['fingerprint'] == fingerprint:
            return _cache['value']
    items = build_wanted()
    value = WantedList(items=items, generated_at=iso(datetime.datetime.utcnow()),
                       etag=items_etag(items))
    with _cache_lock:
        _cache['fingerprint'] = fingerprint
        _cache['value'] = value
    return value


def clear_cache():
    with _cache_lock:
        _cache['fingerprint'] = None
        _cache['value'] = None
