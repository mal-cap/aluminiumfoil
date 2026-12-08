"""The console inventory, read off the catalogue queries Sphaira sends.

Pinned here: which query shapes carry an inventory and which do not, that only Sphaira
is listened to, that the GraphQL read path only enqueues work and never writes the
inventory, and the replacement semantics of the task that does.
"""
import json

import pytest

from acquisition import inventory
from acquisition.inventory import (
    RECORD_TASK, inventory_from_apps_query, note_apps_query, record_inventory,
)
from acquisition.models import ConsoleInventory
from db import Task, db
from gql.filters import AppFilter, AppType, StringFilter

from acquisition_helpers import GAME, GAME_DLC_A, GAME_DLC_B, OTHER, add_user, basic, build

SPHAIRA = {'User-Agent': 'Sphaira/1.1.2'}

NEW_GAMES = """query($page:Int!,$pageSize:Int!,$appIds:[String!]){
  apps(owned:true,appType:[BASE],groupByAppId:true,filter:{appId:{notIn:$appIds}},
       page:$page,pageSize:$pageSize){ total items{ appId } } }"""
UPDATES_PREPASS = """query($page:Int!,$pageSize:Int!,$titleIds:[String!]){
  apps(owned:true,appType:[UPDATE],groupByAppId:true,filter:{titleId:{in:$titleIds}},
       page:$page,pageSize:$pageSize){ total items{appId titleId appVersion} } }"""
UPDATES_PAGE = """query($page:Int!,$pageSize:Int!,$appIds:[String!]){
  apps(owned:true,appType:[UPDATE],groupByAppId:true,filter:{appId:{in:$appIds}},
       page:$page,pageSize:$pageSize){ total items{ appId } } }"""
DLC_PAGE = """query($page:Int!,$pageSize:Int!,$titleIds:[String!],$appIds:[String!]){
  apps(owned:true,appType:[DLC],groupByAppId:true,
       filter:{titleId:{in:$titleIds},appId:{notIn:$appIds}},
       page:$page,pageSize:$pageSize){ total items{ appId } } }"""


@pytest.fixture(autouse=True)
def _forget_recent_reports():
    inventory._recent.clear()
    yield
    inventory._recent.clear()


@pytest.fixture
def shop(tmp_path, monkeypatch):
    shop = build(tmp_path, monkeypatch)
    shop.admin_id = add_user(shop.app, 'admin', admin=True)
    shop.player_id = add_user(shop.app, 'player')
    return shop


def gql(shop, query, variables, headers=None, user='player'):
    response = shop.client.post('/api/graphql', json={'query': query, 'variables': variables},
                                headers={**basic(user), **(headers or {})})
    assert response.status_code == 200, response.get_data(as_text=True)
    assert 'errors' not in response.get_json(), response.get_json()
    return response


def queued_reports(shop):
    with shop.app.app_context():
        return [json.loads(t.input_json) for t in
                Task.query.filter_by(task_name=RECORD_TASK).order_by(Task.id)]


def recorded(shop, kind=None):
    with shop.app.app_context():
        query = ConsoleInventory.query
        if kind:
            query = query.filter_by(kind=kind)
        return sorted(((row.user_id, row.app_id, row.kind) for row in query),
                      key=lambda r: (r[0] is not None, r[0] or 0, r[1]))


# --- Which shapes carry an inventory ---

def ids(*values):
    return StringFilter(in_=list(values))


def test_new_games_carries_the_title_ids():
    report = inventory_from_apps_query(
        True, [AppType.BASE], AppFilter(app_id=StringFilter(not_in=[OTHER, GAME])))
    assert report == {'title_ids': [GAME, OTHER], 'dlc_ids': None}


def test_the_updates_prepass_carries_the_title_ids():
    report = inventory_from_apps_query(
        True, [AppType.UPDATE], AppFilter(title_id=ids(GAME)))
    assert report == {'title_ids': [GAME], 'dlc_ids': None}


def test_the_dlc_page_carries_titles_and_dlc():
    report = inventory_from_apps_query(
        True, [AppType.DLC],
        AppFilter(title_id=ids(GAME), app_id=StringFilter(not_in=[GAME_DLC_B, GAME_DLC_A])))
    assert report == {'title_ids': [GAME], 'dlc_ids': [GAME_DLC_A, GAME_DLC_B]}


def test_an_empty_dlc_list_is_an_inventory_of_no_dlc():
    report = inventory_from_apps_query(
        True, [AppType.DLC], AppFilter(title_id=ids(GAME), app_id=StringFilter(not_in=[])))
    assert report == {'title_ids': [GAME], 'dlc_ids': []}


@pytest.mark.parametrize('owned, app_type, filter', [
    # The updates page lists only what the console is behind on: not an inventory.
    (True, [AppType.UPDATE], AppFilter(app_id=ids('0100000000010800'))),
    # Without owned:true it is not one of Sphaira's shop tabs.
    (None, [AppType.BASE], AppFilter(app_id=StringFilter(not_in=[GAME]))),
    (True, [AppType.BASE], None),
    # notIn on anything but the base list is a browser filter, not an inventory.
    (True, [AppType.DLC], AppFilter(app_id=StringFilter(not_in=[GAME_DLC_A]))),
    (True, None, AppFilter(app_id=StringFilter(not_in=[GAME]))),
])
def test_other_shapes_carry_none(owned, app_type, filter):
    assert inventory_from_apps_query(owned, app_type, filter) is None


def test_malformed_and_wrong_kind_ids_are_dropped():
    report = inventory_from_apps_query(
        True, [AppType.DLC],
        AppFilter(title_id=ids(GAME.lower(), 'nonsense', GAME_DLC_A),
                  app_id=StringFilter(not_in=[GAME_DLC_A, GAME, '12'])))
    assert report == {'title_ids': [GAME], 'dlc_ids': [GAME_DLC_A]}


# --- The hook on Query.apps ---

def test_sphaira_new_games_queues_a_report_without_writing(shop):
    gql(shop, NEW_GAMES, {'page': 1, 'pageSize': 50, 'appIds': [GAME, OTHER]}, SPHAIRA)

    assert queued_reports(shop) == [
        {'user_id': shop.player_id, 'title_ids': [GAME, OTHER], 'dlc_ids': None}]
    # The read path only enqueued; the inventory itself is the task's to write.
    assert recorded(shop) == []


def test_every_sphaira_shape_is_heard(shop):
    gql(shop, UPDATES_PREPASS, {'page': 1, 'pageSize': 1000, 'titleIds': [GAME]}, SPHAIRA)
    assert queued_reports(shop) == [
        {'user_id': shop.player_id, 'title_ids': [GAME], 'dlc_ids': None}]

    gql(shop, DLC_PAGE, {'page': 1, 'pageSize': 50, 'titleIds': [GAME],
                         'appIds': [GAME_DLC_A]}, SPHAIRA)
    gql(shop, UPDATES_PAGE, {'page': 1, 'pageSize': 50, 'appIds': ['0100000000010800']},
        SPHAIRA)

    # The DLC page's report replaced the one still waiting; the Updates page sent none.
    assert queued_reports(shop) == [
        {'user_id': shop.player_id, 'title_ids': [GAME], 'dlc_ids': [GAME_DLC_A]}]


@pytest.mark.parametrize('user_agent', [None, 'Mozilla/5.0', 'cyberfoil', 'sphaira/1.0'])
def test_only_sphaira_is_listened_to(shop, user_agent):
    headers = {'User-Agent': user_agent} if user_agent else {}
    gql(shop, NEW_GAMES, {'page': 1, 'pageSize': 50, 'appIds': [GAME]}, headers)
    assert queued_reports(shop) == []


def test_a_repeated_report_is_queued_once(shop):
    variables = {'page': 1, 'pageSize': 50, 'appIds': [GAME]}
    gql(shop, NEW_GAMES, variables, SPHAIRA)
    with shop.app.app_context():
        # The first one ran meanwhile, so dedup on the queue would not catch the second.
        Task.query.delete()
        db.session.commit()
    gql(shop, NEW_GAMES, {**variables, 'page': 2}, SPHAIRA)
    assert queued_reports(shop) == []


def test_a_caller_without_shop_access_is_not_heard(shop):
    add_user(shop.app, 'noshop', shop=False)
    response = shop.client.post(
        '/api/graphql', json={'query': NEW_GAMES,
                              'variables': {'page': 1, 'pageSize': 50, 'appIds': [GAME]}},
        headers={**basic('noshop'), **SPHAIRA})
    assert response.status_code == 403
    assert queued_reports(shop) == []


def test_the_hook_never_breaks_the_catalogue(shop, monkeypatch):
    import tasks as tasks_mod

    def explode(*args, **kwargs):
        raise RuntimeError('queue unavailable')
    monkeypatch.setattr(tasks_mod, 'enqueue_task', explode)

    response = gql(shop, NEW_GAMES, {'page': 1, 'pageSize': 50, 'appIds': [GAME]}, SPHAIRA)
    assert response.get_json()['data']['apps']['total'] == 0


def test_note_outside_a_request_does_nothing(shop):
    with shop.app.app_context():
        note_apps_query(None, True, [AppType.BASE], AppFilter(app_id=StringFilter(not_in=[])))


# --- Recording ---

def test_titles_are_replaced_on_each_report(shop):
    with shop.app.app_context():
        record_inventory(shop.player_id, [GAME, OTHER])
        first = {r.app_id: r.first_seen_at for r in ConsoleInventory.query}
        record_inventory(shop.player_id, [GAME])
        rows = ConsoleInventory.query.all()

    assert [(r.app_id, r.kind) for r in rows] == [(GAME, 'base')]
    # Still installed, so still the moment it was first seen.
    assert rows[0].first_seen_at == first[GAME]


def test_dlc_are_replaced_only_when_sent(shop):
    with shop.app.app_context():
        record_inventory(shop.player_id, [GAME], [GAME_DLC_A, GAME_DLC_B])
        record_inventory(shop.player_id, [GAME])
    assert recorded(shop, 'dlc') == [(shop.player_id, GAME_DLC_A, 'dlc'),
                                     (shop.player_id, GAME_DLC_B, 'dlc')]

    with shop.app.app_context():
        record_inventory(shop.player_id, [GAME], [GAME_DLC_B])
    assert recorded(shop, 'dlc') == [(shop.player_id, GAME_DLC_B, 'dlc')]


def test_each_user_has_their_own_inventory(shop):
    with shop.app.app_context():
        record_inventory(shop.player_id, [GAME])
        record_inventory(shop.admin_id, [OTHER])
        record_inventory(shop.player_id, [])
    assert recorded(shop) == [(shop.admin_id, OTHER, 'base')]


def test_with_auth_off_an_anonymous_console_is_kept_apart(tmp_path, monkeypatch):
    shop = build(tmp_path, monkeypatch)
    # No admin yet, so auth is off: a regular user can exist next to anonymous callers.
    player_id = add_user(shop.app, 'player')
    with shop.app.app_context():
        record_inventory(None, [GAME])
        record_inventory(player_id, [OTHER])
        record_inventory(None, [OTHER])
    assert recorded(shop) == [(None, OTHER, 'base'), (player_id, OTHER, 'base')]


def test_a_report_for_a_deleted_user_is_dropped(shop):
    with shop.app.app_context():
        record_inventory(9999, [GAME])
    assert recorded(shop) == []


def test_the_task_validates_its_input(shop):
    import tasks as tasks_mod
    with shop.app.app_context():
        tasks_mod.TASK_REGISTRY[RECORD_TASK](
            user_id=shop.player_id, title_ids=['junk', GAME_DLC_A, GAME], dlc_ids=[GAME])
    assert recorded(shop) == [(shop.player_id, GAME, 'base')]
    assert tasks_mod.task_display_name(RECORD_TASK, {'title_ids': [GAME], 'dlc_ids': []}) \
        == 'Record console inventory (1 titles, 0 DLC)'


def test_deleting_a_user_deletes_their_inventory(shop):
    from db import User
    with shop.app.app_context():
        record_inventory(shop.player_id, [GAME])
        User.query.filter_by(id=shop.player_id).delete()
        db.session.commit()
    assert recorded(shop) == []


# --- Who may report, and how much (review H1, M2) ---

def anonymous_gql(shop, query, variables):
    """A catalogue query with no credentials, as anyone on a public shop can send."""
    response = shop.client.post('/api/graphql', json={'query': query, 'variables': variables},
                                headers=SPHAIRA)
    assert response.status_code == 200, response.get_data(as_text=True)
    return response


def test_an_anonymous_caller_on_a_public_shop_reports_nothing(shop):
    """On a public shop anyone may browse, but only a known user's console is recorded:
    an anonymous report would drive the wanted feed, and so the downloader."""
    from acquisition import wanted as wanted_mod
    from settings import set_shop_settings
    with shop.app.app_context():
        set_shop_settings({'public': True})
    wanted_mod.clear_cache()

    anonymous_gql(shop, NEW_GAMES, {'page': 1, 'pageSize': 1, 'appIds': [GAME]})

    assert queued_reports(shop) == []
    with shop.app.app_context():
        assert wanted_mod.current_wanted().items == []


def test_an_anonymous_report_is_dropped_by_the_task_once_accounts_exist(shop):
    """The queue can hold one from before the fix, or one an admin typed in."""
    with shop.app.app_context():
        record_inventory(None, [GAME])
    assert recorded(shop) == []


def test_anonymous_inventory_left_over_does_not_make_anything_wanted(shop):
    from acquisition import wanted as wanted_mod
    with shop.app.app_context():
        db.session.add(ConsoleInventory(user_id=None, app_id=GAME, kind='base'))
        db.session.commit()
        wanted_mod.clear_cache()
        assert wanted_mod.current_wanted().items == []


def test_a_report_is_capped(shop, caplog):
    many = [f'0100{n:08X}0000' for n in range(1, inventory.MAX_REPORT_IDS + 2)]
    with caplog.at_level('WARNING', logger='main'):
        gql(shop, NEW_GAMES, {'page': 1, 'pageSize': 1, 'appIds': many}, SPHAIRA)

    [report] = queued_reports(shop)
    assert report['title_ids'] == sorted(many)[:inventory.MAX_REPORT_IDS]
    assert 'ignoring the rest' in caplog.text


def test_ids_titledb_does_not_know_are_not_recorded(shop):
    from acquisition_helpers import UNKNOWN
    with shop.app.app_context():
        record_inventory(shop.player_id, [GAME, UNKNOWN], [GAME_DLC_A, '0100000000991001'])
    assert recorded(shop) == [(shop.player_id, GAME, 'base'),
                              (shop.player_id, GAME_DLC_A, 'dlc')]


def test_without_titledb_every_well_formed_id_is_recorded(tmp_path, monkeypatch):
    from acquisition_helpers import UNKNOWN
    shop = build(tmp_path, monkeypatch, titledb_loaded=False)
    player_id = add_user(shop.app, 'player')
    with shop.app.app_context():
        record_inventory(player_id, [GAME, UNKNOWN])
    assert [row[1] for row in recorded(shop)] == [GAME, UNKNOWN]


# --- One report waiting per user, applied in order (review L1, M2) ---

def test_a_newer_report_replaces_the_one_waiting(shop):
    gql(shop, DLC_PAGE, {'page': 1, 'pageSize': 50, 'titleIds': [GAME],
                         'appIds': [GAME_DLC_A]}, SPHAIRA)
    gql(shop, NEW_GAMES, {'page': 1, 'pageSize': 50, 'appIds': [GAME, OTHER]}, SPHAIRA)
    gql(shop, NEW_GAMES, {'page': 1, 'pageSize': 50, 'appIds': [OTHER]}, SPHAIRA, user='admin')

    # The player's newest titles, keeping the DLC list the newer report did not carry.
    assert queued_reports(shop) == [
        {'user_id': shop.player_id, 'title_ids': [GAME, OTHER], 'dlc_ids': [GAME_DLC_A]},
        {'user_id': shop.admin_id, 'title_ids': [OTHER], 'dlc_ids': None},
    ]


def test_a_running_report_is_not_replaced(shop):
    gql(shop, NEW_GAMES, {'page': 1, 'pageSize': 50, 'appIds': [GAME]}, SPHAIRA)
    with shop.app.app_context():
        Task.query.update({'status': 'running'})
        db.session.commit()
    gql(shop, NEW_GAMES, {'page': 1, 'pageSize': 50, 'appIds': [OTHER]}, SPHAIRA)
    assert [r['title_ids'] for r in queued_reports(shop)] == [[GAME], [OTHER]]


def test_reports_run_one_at_a_time():
    import tasks as tasks_mod
    assert RECORD_TASK in tasks_mod.blocked_task_names([RECORD_TASK])
    assert RECORD_TASK not in tasks_mod.blocked_task_names([])


def test_an_id_is_recorded_once_per_user_and_kind(shop):
    import sqlalchemy.exc
    for user_id in (shop.player_id, None):
        with shop.app.app_context():
            for _ in range(2):
                db.session.add(ConsoleInventory(user_id=user_id, app_id=GAME, kind='base'))
            with pytest.raises(sqlalchemy.exc.IntegrityError):
                db.session.commit()
            db.session.rollback()


def test_two_reports_racing_record_one_row(shop):
    """Both read 'absent' before either writes, as two workers could."""
    import threading
    from acquisition.inventory import replace_inventory
    both_read = threading.Barrier(2)
    errors = []

    def worker():
        try:
            with shop.app.app_context():
                ConsoleInventory.query.filter_by(user_id=shop.player_id, kind='base').all()
                both_read.wait()
                replace_inventory(shop.player_id, 'base', [GAME])
                db.session.commit()
        except Exception as e:  # noqa: BLE001 - reported below
            errors.append(e)

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert not errors, errors
    assert recorded(shop) == [(shop.player_id, GAME, 'base')]


# --- The read path never stalls on the write lock (review L7) ---

def hold_write_lock(shop):
    """Another connection holding the database's write lock, as a busy worker would."""
    from db import db as db_
    with shop.app.app_context():
        connection = db_.engine.raw_connection()
    connection.cursor().execute('BEGIN IMMEDIATE')
    return connection


def test_a_busy_database_skips_the_report_quickly(shop):
    import time
    variables = {'page': 1, 'pageSize': 50, 'appIds': [GAME]}
    blocker = hold_write_lock(shop)
    try:
        started = time.monotonic()
        response = gql(shop, NEW_GAMES, variables, SPHAIRA)
        elapsed = time.monotonic() - started
    finally:
        blocker.rollback()
        blocker.close()

    assert response.get_json()['data']['apps']['total'] == 0
    assert elapsed < 5, f'the catalogue waited {elapsed:.1f}s on the write lock'
    assert queued_reports(shop) == []

    # Not remembered as sent: the same report goes through once the lock is free.
    gql(shop, NEW_GAMES, variables, SPHAIRA)
    assert [r['title_ids'] for r in queued_reports(shop)] == [[GAME]]
