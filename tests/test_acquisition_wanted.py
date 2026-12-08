"""The wanted list: requests, installed games and the library, combined.

The pure function is tested on plain values; the database-fed and cached version on a
small catalogue (see acquisition_helpers).
"""
import datetime

import pytest

from acquisition import wanted as wanted_mod
from acquisition.inventory import record_inventory
from acquisition.models import TitleRequest
from acquisition.settings import set_acquisition_settings
from acquisition.wanted import (
    Catalog, InstalledTitle, OpenRequest, TitleDBUnavailable, compute_wanted,
    current_wanted, request_satisfied,
)
from db import db

from acquisition_helpers import (
    GAME, GAME_DLC_A, GAME_DLC_B, GAME_UPDATE, OTHER, OTHER_UPDATE, UNKNOWN, V1, V2,
    add_user, build, own,
)

T0 = datetime.datetime(2026, 12, 8, 4, 0, 0)
T1 = datetime.datetime(2026, 12, 8, 5, 0, 0)
CATALOG = Catalog(latest_update={GAME: V2},
                  names={GAME: 'Example Game', GAME_DLC_A: 'Example Extra A'})


def req(request_id, app_id, kind, min_version=None, user='player', at=T0):
    return OpenRequest(request_id, user, app_id, kind, min_version, at)


# --- The pure function ---

def test_an_open_request_is_wanted_until_owned():
    items = compute_wanted([req(1, GAME_DLC_A, 'dlc')], [], {}, CATALOG)
    assert items == [{
        'key': GAME_DLC_A, 'app_id': GAME_DLC_A, 'base_id': GAME, 'kind': 'dlc',
        'min_version': None, 'name': 'Example Game', 'content_name': 'Example Extra A',
        'owned_version': None, 'since': '2026-12-08T04:00:00Z',
        'sources': [{'type': 'request', 'request_id': 1, 'user': 'player'}],
    }]
    assert compute_wanted([req(1, GAME_DLC_A, 'dlc')], [], {GAME_DLC_A: 0}, CATALOG) == []


def test_a_base_request_is_satisfied_by_any_owned_version():
    assert compute_wanted([req(1, OTHER, 'base')], [], {OTHER: 0}, CATALOG) == []
    [item] = compute_wanted([req(1, OTHER, 'base')], [], {}, CATALOG)
    assert (item['kind'], item['min_version'], item['name']) == ('base', None, None)


def test_an_update_request_wants_at_least_its_version():
    [item] = compute_wanted([req(1, GAME_UPDATE, 'update', V1)], [], {GAME_UPDATE: 0},
                            CATALOG)
    # Raised to the newest titledb knows: a newer update still answers the request.
    assert item['min_version'] == V2
    assert item['owned_version'] == 0
    assert item['content_name'] is None


def test_an_update_request_chases_the_newest_update():
    # Asked for at V1, but titledb now knows V2: owning V1 is no longer enough.
    requests = [req(1, GAME_UPDATE, 'update', V1)]
    [item] = compute_wanted(requests, [], {GAME_UPDATE: V1}, CATALOG)
    assert item['min_version'] == V2
    assert [s['request_id'] for s in item['sources']] == [1]
    assert compute_wanted(requests, [], {GAME_UPDATE: V2}, CATALOG) == []


def test_requests_for_older_and_newer_updates_merge_into_one_item():
    requests = [req(1, GAME_UPDATE, 'update', V1), req(2, GAME_UPDATE, 'update', V2, at=T1)]
    [item] = compute_wanted(requests, [], {GAME_UPDATE: V1}, CATALOG)
    assert item['min_version'] == V2
    assert [s['request_id'] for s in item['sources']] == [1, 2]


def test_an_installed_game_wants_its_newest_update():
    installed = [InstalledTitle('player', GAME, T0)]
    [item] = compute_wanted([], installed, {}, CATALOG)
    assert item['app_id'] == GAME_UPDATE
    assert item['kind'] == 'update'
    assert item['min_version'] == V2
    assert item['sources'] == [{'type': 'inventory', 'user': 'player',
                                'installed_version': None}]

    assert compute_wanted([], installed, {GAME_UPDATE: V1}, CATALOG)[0]['owned_version'] == V1
    assert compute_wanted([], installed, {GAME_UPDATE: V2}, CATALOG) == []


def test_update_auto_want_can_be_switched_off():
    installed = [InstalledTitle('player', GAME, T0)]
    assert compute_wanted([], installed, {}, CATALOG, want_updates=False) == []


def test_a_base_request_also_wants_the_newest_update():
    [base, update] = compute_wanted([req(1, GAME, 'base')], [], {}, CATALOG)
    assert (base['app_id'], base['kind']) == (GAME, 'base')
    assert (update['app_id'], update['kind'], update['min_version']) == (GAME_UPDATE, 'update', V2)
    assert update['sources'] == [{'type': 'request', 'request_id': 1, 'user': 'player'}]


def test_a_requested_base_once_owned_still_wants_its_update_until_it_is_owned():
    [update] = compute_wanted([req(1, GAME, 'base')], [], {GAME: 0}, CATALOG)
    assert update['app_id'] == GAME_UPDATE
    [update] = compute_wanted([req(1, GAME, 'base')], [], {GAME: 0, GAME_UPDATE: V1}, CATALOG)
    assert update['owned_version'] == V1
    # A base release that carried the newest update leaves nothing wanted.
    assert compute_wanted([req(1, GAME, 'base')], [], {GAME: 0, GAME_UPDATE: V2}, CATALOG) == []


def test_a_requested_base_with_no_update_wants_only_the_base():
    [item] = compute_wanted([req(1, OTHER, 'base')], [], {}, CATALOG)
    assert item['app_id'] == OTHER


def test_a_base_request_and_an_installed_copy_share_one_update_item():
    [_, update] = compute_wanted([req(1, GAME, 'base')], [InstalledTitle('friend', GAME, T1)],
                                 {}, CATALOG)
    assert update['since'] == '2026-12-08T04:00:00Z'
    assert [s['type'] for s in update['sources']] == ['request', 'inventory']


def test_the_update_of_a_requested_base_follows_the_auto_want_switch():
    [item] = compute_wanted([req(1, GAME, 'base')], [], {}, CATALOG, want_updates=False)
    assert item['app_id'] == GAME


def test_an_installed_game_with_no_update_wants_nothing():
    assert compute_wanted([], [InstalledTitle('player', OTHER, T0)], {}, CATALOG) == []


def test_missing_dlc_of_an_installed_game_is_not_wanted():
    """D1: offered on the title page, never wanted on its own."""
    installed = [InstalledTitle('player', GAME, T0)]
    items = compute_wanted([], installed, {GAME_UPDATE: V2}, CATALOG)
    assert items == []


def test_sources_merge_into_one_item_per_app_id():
    requests = [req(7, GAME_UPDATE, 'update', V1, user='admin', at=T1),
                req(3, GAME_UPDATE, 'update', V1, user='player', at=T1)]
    installed = [InstalledTitle('player', GAME, T1), InstalledTitle(None, GAME, T0),
                 InstalledTitle('admin', GAME, T1)]
    [item] = compute_wanted(requests, installed, {}, CATALOG)
    assert item['since'] == '2026-12-08T04:00:00Z'
    assert item['sources'] == [
        {'type': 'request', 'request_id': 3, 'user': 'player'},
        {'type': 'request', 'request_id': 7, 'user': 'admin'},
        {'type': 'inventory', 'user': 'admin', 'installed_version': None},
        {'type': 'inventory', 'user': 'player', 'installed_version': None},
        {'type': 'inventory', 'user': None, 'installed_version': None},
    ]


def test_items_are_ordered_by_app_id():
    requests = [req(1, OTHER, 'base'), req(2, GAME_DLC_B, 'dlc'), req(3, GAME, 'base')]
    # GAME's base request brings its update along.
    ids = [i['app_id'] for i in compute_wanted(requests, [], {}, CATALOG)]
    assert ids == sorted([GAME, GAME_UPDATE, GAME_DLC_B, OTHER])


@pytest.mark.parametrize('kind, min_version, owned, satisfied', [
    ('base', None, None, False), ('base', None, 0, True),
    ('dlc', None, 0, True), ('update', V2, V1, False), ('update', V2, V2, True),
    ('update', None, 0, True),
])
def test_request_satisfied(kind, min_version, owned, satisfied):
    assert request_satisfied(kind, min_version, owned) is satisfied


@pytest.mark.parametrize('min_version, owned, latest, satisfied', [
    (V1, V1, V2, False), (V1, V2, V2, True), (V2, V2, V1, True), (V1, V1, None, True),
])
def test_an_update_request_needs_the_newer_of_its_version_and_the_latest(
        min_version, owned, latest, satisfied):
    assert request_satisfied('update', min_version, owned, latest) is satisfied


# --- Fed from the database ---

@pytest.fixture
def shop(tmp_path, monkeypatch):
    wanted_mod.clear_cache()
    shop = build(tmp_path, monkeypatch)
    shop.player_id = add_user(shop.app, 'player')
    yield shop
    wanted_mod.clear_cache()


def add_request(shop, app_id, kind, min_version=None, status='open', user_id=None):
    with shop.app.app_context():
        row = TitleRequest(user_id=user_id or shop.player_id, app_id=app_id, kind=kind,
                           min_version=min_version, status=status)
        db.session.add(row)
        db.session.commit()
        return row.id


def wanted_ids(shop):
    with shop.app.app_context():
        return [(i['app_id'], i['min_version']) for i in current_wanted().items]


def test_requests_inventory_and_library_combine(shop):
    add_request(shop, GAME_DLC_A, 'dlc')
    add_request(shop, OTHER, 'base', status='denied')
    with shop.app.app_context():
        record_inventory(shop.player_id, [GAME, OTHER])
    assert wanted_ids(shop) == [(GAME_UPDATE, V2), (GAME_DLC_A, None)]

    own(shop.app, GAME_UPDATE, V2)
    own(shop.app, GAME_DLC_A, 0)
    assert wanted_ids(shop) == []


def test_unowned_app_rows_do_not_count_as_owned(shop):
    with shop.app.app_context():
        record_inventory(shop.player_id, [GAME])
    own(shop.app, GAME_UPDATE, V2, owned=False)
    assert wanted_ids(shop) == [(GAME_UPDATE, V2)]


def test_names_come_from_titledb(shop):
    add_request(shop, GAME_DLC_B, 'dlc')
    add_request(shop, UNKNOWN, 'base')
    with shop.app.app_context():
        items = current_wanted().items
    assert [(i['name'], i['content_name']) for i in items] == [
        ('Example Game', 'Example Extra B'), (None, None)]


def test_the_cache_follows_every_input(shop):
    with shop.app.app_context():
        first = current_wanted()
        assert current_wanted() is first

        record_inventory(shop.player_id, [GAME])
        second = current_wanted()
        assert second is not first and second.etag != first.etag

        set_acquisition_settings({'auto_want_updates': False})
        assert current_wanted().items == []
        set_acquisition_settings({'auto_want_updates': True})
        assert current_wanted().etag == second.etag

    request_id = add_request(shop, GAME_DLC_A, 'dlc')
    assert len(wanted_ids(shop)) == 2
    with shop.app.app_context():
        db.session.get(TitleRequest, request_id).status = 'denied'
        db.session.commit()
    assert wanted_ids(shop) == [(GAME_UPDATE, V2)]

    own(shop.app, GAME_UPDATE, V2)
    assert wanted_ids(shop) == []


def test_an_unchanged_list_keeps_its_etag_across_reconnects(shop):
    with shop.app.app_context():
        record_inventory(shop.player_id, [GAME])
        before = current_wanted()
        record_inventory(shop.player_id, [GAME])
        after = current_wanted()
    assert after.etag == before.etag
    assert after.items == before.items


def test_a_titledb_update_is_noticed(shop, monkeypatch):
    with shop.app.app_context():
        record_inventory(shop.player_id, [GAME])
        before = current_wanted()
        monkeypatch.setattr(wanted_mod, 'titledb_imported_at', lambda: '2099-01-01T00:00:00Z')
        monkeypatch.setattr(wanted_mod, 'catalog_for',
                            lambda bases, named: Catalog(latest_update={GAME: V2 * 2}))
        assert current_wanted().items[0]['min_version'] == V2 * 2
        assert current_wanted().etag != before.etag


def test_an_empty_titledb_means_unknown(tmp_path, monkeypatch):
    wanted_mod.clear_cache()
    shop = build(tmp_path, monkeypatch, titledb_loaded=False)
    with shop.app.app_context():
        with pytest.raises(TitleDBUnavailable):
            current_wanted()


def test_a_missing_titledb_means_unknown(shop, monkeypatch):
    with shop.app.app_context():
        monkeypatch.setattr(wanted_mod, 'titledb_imported_at', lambda: None)
        with pytest.raises(TitleDBUnavailable):
            current_wanted()


# --- The fingerprint sees every ownership change (review L2) ---

UPDATES = ['0100000000030800', '0100000000040800', '0100000000050800', '0100000000060800']


def test_the_fingerprint_sees_an_ownership_swap_with_equal_id_sums(shop):
    """Owning rows {1, 4} instead of {2, 3}: same count, same SUM(owned * id)."""
    from db import Apps
    for app_id in UPDATES:
        own(shop.app, app_id, version=V2, owned=False)
    with shop.app.app_context():
        rows = sorted(Apps.query.all(), key=lambda r: r.id)
        rows[0].owned = rows[3].owned = True
        db.session.commit()
        before = wanted_mod.state_fingerprint()
        rows[0].owned = rows[3].owned = False
        rows[1].owned = rows[2].owned = True
        db.session.commit()
        after = wanted_mod.state_fingerprint()
    assert before != after


def test_the_fingerprint_sees_a_reused_app_row_id(shop):
    """apps is not AUTOINCREMENT: a deleted row's id comes back for different content."""
    from db import Apps
    own(shop.app, UPDATES[0], version=V1)
    with shop.app.app_context():
        before = wanted_mod.state_fingerprint()
        row = Apps.query.one()
        row_id, title_id = row.id, row.title_id
        db.session.delete(row)
        db.session.commit()
        db.session.add(Apps(id=row_id, title_id=title_id, app_id=UPDATES[0],
                            app_version=str(V2), app_type=row.app_type, owned=True))
        db.session.commit()
        assert wanted_mod.state_fingerprint() != before


def test_the_fingerprint_is_stable_when_nothing_changes(shop):
    own(shop.app, UPDATES[0], version=V1)
    with shop.app.app_context():
        assert wanted_mod.state_fingerprint() == wanted_mod.state_fingerprint()
