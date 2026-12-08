"""Requests over the UI's JSON endpoints, and the Requests page itself."""
import pytest

from acquisition import wanted as wanted_mod
from acquisition.inventory import record_inventory
from acquisition.models import TitleRequest
from db import db
from settings import set_shop_settings

from acquisition_helpers import (
    GAME, GAME_DLC_A, GAME_DLC_B, GAME_UPDATE, OTHER, OTHER_UPDATE, V1, V2,
    add_user, basic, build, own,
)


@pytest.fixture
def shop(tmp_path, monkeypatch):
    wanted_mod.clear_cache()
    shop = build(tmp_path, monkeypatch)
    shop.admin_id = add_user(shop.app, 'admin', admin=True)
    shop.player_id = add_user(shop.app, 'player')
    shop.other_id = add_user(shop.app, 'other')
    yield shop
    wanted_mod.clear_cache()


def create(shop, app_id, user='player', **extra):
    return shop.client.post('/api/requests', json={'app_id': app_id, **extra},
                            headers=basic(user))


def listing(shop, user='player'):
    response = shop.client.get('/api/requests', headers=basic(user))
    assert response.status_code == 200, response.get_data(as_text=True)
    return response.get_json()


# --- Creating ---

@pytest.mark.parametrize('app_id, kind, min_version', [
    (GAME, 'base', None), (GAME_DLC_A, 'dlc', None), (GAME_UPDATE, 'update', V2),
])
def test_the_kind_comes_from_the_id(shop, app_id, kind, min_version):
    response = create(shop, app_id.lower())
    assert response.status_code == 201
    request = response.get_json()['request']
    assert (request['app_id'], request['kind'], request['min_version']) == \
        (app_id, kind, min_version)
    assert request['state'] == 'wanted' and request['user'] == 'player'


@pytest.mark.parametrize('body, status', [
    ({'app_id': 'nonsense'}, 400),
    ({'app_id': None}, 400),
    ({'app_id': OTHER_UPDATE}, 400),           # titledb knows no update for it
    ({'app_id': GAME_UPDATE, 'min_version': -1}, 400),
    ({'app_id': GAME_UPDATE, 'min_version': 'x'}, 400),
    ({'app_id': GAME, 'note': 5}, 400),
])
def test_invalid_requests_are_refused(shop, body, status):
    response = shop.client.post('/api/requests', json=body, headers=basic('player'))
    assert response.status_code == status
    assert response.get_json()['error']
    with shop.app.app_context():
        assert TitleRequest.query.count() == 0


def test_an_explicit_update_version_is_kept(shop):
    response = create(shop, GAME_UPDATE, min_version=V1)
    assert response.get_json()['request']['min_version'] == V1


def test_asking_twice_returns_the_same_request(shop):
    first = create(shop, GAME_DLC_A).get_json()['request']
    again = create(shop, GAME_DLC_A)
    assert again.status_code == 200
    assert again.get_json()['created'] is False
    assert again.get_json()['request']['id'] == first['id']
    # Someone else asking is a request of their own: both are reasons it is wanted.
    assert create(shop, GAME_DLC_A, user='other').status_code == 201


def test_an_update_request_stays_open_until_the_newest_update_is_owned(shop):
    first = create(shop, GAME_UPDATE, min_version=V1).get_json()['request']
    own(shop.app, GAME_UPDATE, V1)
    # Titledb knows V2, so owning V1 does not answer the request.
    assert {r['id']: r['state'] for r in listing(shop)['requests']} == {first['id']: 'wanted'}
    again = create(shop, GAME_UPDATE)
    assert again.status_code == 200
    assert again.get_json()['request']['id'] == first['id']
    assert again.get_json()['request']['min_version'] == V2
    own(shop.app, GAME_UPDATE, V2)
    assert {r['id']: r['state'] for r in listing(shop)['requests']} == {first['id']: 'owned'}


def test_what_the_library_has_cannot_be_requested(shop):
    own(shop.app, GAME, 0)
    response = create(shop, GAME)
    assert response.status_code == 409


def test_a_note_is_trimmed_and_kept(shop):
    request = create(shop, GAME, note='  for the weekend  ').get_json()['request']
    assert request['note'] == 'for the weekend'


def test_an_unknown_update_while_titledb_is_down_is_a_503(shop, monkeypatch):
    monkeypatch.setattr(wanted_mod, 'titledb_imported_at', lambda: None)
    import acquisition.title_requests as tr
    monkeypatch.setattr(tr, 'titledb_imported_at', lambda: None)
    assert create(shop, GAME_UPDATE).status_code == 503


def test_anonymous_callers_cannot_request(shop):
    set_shop_settings({'public': True})
    response = shop.client.post('/api/requests', json={'app_id': GAME})
    assert response.status_code == 401
    # They may still look.
    assert shop.client.get('/api/requests').status_code == 200


def test_private_shop_needs_credentials(shop):
    assert shop.client.get('/api/requests').status_code == 401
    add_user(shop.app, 'noshop', shop=False)
    assert shop.client.get('/api/requests', headers=basic('noshop')).status_code == 403


def test_with_auth_off_anyone_can_request(tmp_path, monkeypatch):
    wanted_mod.clear_cache()
    shop = build(tmp_path, monkeypatch)
    response = shop.client.post('/api/requests', json={'app_id': GAME})
    assert response.status_code == 201
    assert response.get_json()['request']['user'] is None
    assert shop.client.post('/api/requests', json={'app_id': GAME}).status_code == 200


# --- Denying and deleting ---

def test_only_admins_deny(shop):
    request_id = create(shop, GAME).get_json()['request']['id']
    assert shop.client.post(f'/api/requests/{request_id}/deny', json={},
                            headers=basic('player')).status_code == 403
    assert shop.client.post(f'/api/requests/{request_id}/deny', json={},
                            headers=basic('admin')).status_code == 200
    [row] = listing(shop)['requests']
    assert row['state'] == 'denied'
    assert listing(shop)['wanted'] == {}

    # A denied request is not reopened by asking again - unless an admin asks.
    assert create(shop, GAME).status_code == 409
    with shop.app.app_context():
        db.session.get(TitleRequest, request_id).user_id = shop.admin_id
        db.session.commit()
    assert create(shop, GAME, user='admin').status_code == 200
    assert listing(shop)['requests'][0]['state'] == 'wanted'


def test_deny_wants_json(shop):
    request_id = create(shop, GAME).get_json()['request']['id']
    response = shop.client.post(f'/api/requests/{request_id}/deny', headers=basic('admin'))
    assert response.status_code == 415


def test_admins_delete_anything_and_requesters_their_own(shop):
    mine = create(shop, GAME).get_json()['request']['id']
    theirs = create(shop, OTHER, user='other').get_json()['request']['id']

    assert shop.client.delete(f'/api/requests/{theirs}', headers=basic('player')).status_code == 403
    assert shop.client.delete(f'/api/requests/{mine}', headers=basic('player')).status_code == 200
    assert shop.client.delete(f'/api/requests/{theirs}', headers=basic('admin')).status_code == 200
    assert shop.client.delete(f'/api/requests/{theirs}', headers=basic('admin')).status_code == 404
    assert listing(shop)['requests'] == []


def test_permissions_are_spelled_out_per_row(shop):
    create(shop, GAME)
    create(shop, OTHER, user='other')
    rows = {r['app_id']: r for r in listing(shop)['requests']}
    assert (rows[GAME]['can_delete'], rows[GAME]['can_deny']) == (True, False)
    assert (rows[OTHER]['can_delete'], rows[OTHER]['can_deny']) == (False, False)
    admin_rows = listing(shop, 'admin')['requests']
    assert all(r['can_delete'] and r['can_deny'] for r in admin_rows)


# --- The listing ---

def test_the_listing_says_why_and_lists_automatic_wants(shop):
    create(shop, GAME_DLC_A)
    with shop.app.app_context():
        record_inventory(shop.other_id, [GAME])
    body = listing(shop)
    assert body['titledb_available'] is True
    assert [r['content_name'] for r in body['requests']] == ['Example Extra A']
    assert body['wanted'][GAME_DLC_A]['sources'][0]['user'] == 'player'
    assert [i['app_id'] for i in body['automatic']] == [GAME_UPDATE]
    assert body['automatic'][0]['sources'][0] == {
        'type': 'inventory', 'user': 'other', 'installed_version': None}


def test_the_listing_survives_titledb_being_down(shop, monkeypatch):
    create(shop, GAME_DLC_A)
    monkeypatch.setattr(wanted_mod, 'titledb_imported_at', lambda: None)
    import acquisition.title_requests as tr
    monkeypatch.setattr(tr, 'titledb_imported_at', lambda: None)
    body = listing(shop)
    assert body['titledb_available'] is False
    assert body['requests'][0]['state'] == 'wanted'
    assert body['requests'][0]['name'] is None


# --- The title page's view ---

def test_title_overview_offers_dlc_and_flags_wanted(shop):
    own(shop.app, GAME, 0)
    own(shop.app, GAME_DLC_B, 0)
    create(shop, GAME_DLC_A)
    with shop.app.app_context():
        record_inventory(shop.player_id, [GAME])
    body = shop.client.get(f'/api/requests/title/{GAME_DLC_A}', headers=basic('player')).get_json()
    assert body['base_id'] == GAME
    assert body['dlc'] == [
        {'app_id': GAME_DLC_A, 'name': 'Example Extra A', 'owned': False},
        {'app_id': GAME_DLC_B, 'name': 'Example Extra B', 'owned': True},
    ]
    assert set(body['wanted']) == {GAME_DLC_A, GAME_UPDATE}
    assert body['latest_update'] == V2
    assert [r['app_id'] for r in body['requests']] == [GAME_DLC_A]
    assert body['can_request'] is True


def test_title_overview_of_a_bad_id_is_a_404(shop):
    assert shop.client.get('/api/requests/title/zzz', headers=basic('player')).status_code == 404


# --- Pages (on the real app, which carries every route the layout links to) ---

def login(shop_app, user):
    from capture.fixture import PASSWORDS
    shop_app.client.post('/login', data={'user': user, 'password': PASSWORDS[user]})


def test_the_requests_page_renders_with_prefix_safe_urls(shop_app):
    login(shop_app, 'shopper')
    response = shop_app.client.get('/requests')
    assert response.status_code == 200
    page = response.get_data(as_text=True)
    assert 'data-kind="dlc"' in page
    assert 'href="/requests"' in page  # the nav link

    prefixed = shop_app.client.get('/requests', environ_overrides={'SCRIPT_NAME': '/foil'})
    page = prefixed.get_data(as_text=True)
    assert '"/foil/api/requests"' in page
    assert '"/foil/api/graphql"' in page
    assert '"/foil/title/__ID__"' in page
    assert 'href="/foil/requests"' in page


def test_the_requests_page_is_gated_like_the_library(shop_app):
    assert shop_app.client.get('/requests').status_code == 302
    set_shop_settings({'public': True})
    assert shop_app.client.get('/requests').status_code == 200


# --- Realtime ---

def test_the_requests_topic_moves_when_requests_do(shop):
    import realtime
    from acquisition import events
    assert realtime.TOPICS['requests'].access == 'shop'
    with shop.app.app_context():
        events._last['revision'] = None
        snapshot = events.requests_snapshot()
        assert [e[0] for e in events.requests_poll()] == ['update']
        assert events.requests_poll() == []
    create(shop, GAME)
    with shop.app.app_context():
        [(kind, data)] = events.requests_poll()
    assert kind == 'update' and data['revision'] != snapshot['revision']


def test_the_title_page_loads_the_request_decorations(shop_app):
    login(shop_app, 'shopper')
    page = shop_app.client.get(f'/title/{GAME}',
                               environ_overrides={'SCRIPT_NAME': '/foil'}).get_data(as_text=True)
    assert '/foil/static/js/title_requests.js' in page
    assert f'data-overview-url="/foil/api/requests/title/{GAME}"' in page
    assert 'data-create-url="/foil/api/requests"' in page
    assert 'TitleRequests.decorate(' in page
