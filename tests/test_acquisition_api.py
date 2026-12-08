"""/api/acquisition/v1: auth, the wanted feed, its caching, and the import hint."""
import datetime
import json
import os

import pytest

from acquisition import wanted as wanted_mod
from acquisition.apikeys import api_key_status, generate_api_key, revoke_api_key
from acquisition.inventory import record_inventory
from acquisition.models import TitleRequest
from db import Task, db
from settings import add_library_path_to_settings

from acquisition_helpers import GAME, GAME_DLC_A, GAME_UPDATE, V2, add_user, basic, build, own

BASE = '/api/acquisition/v1'


@pytest.fixture
def shop(tmp_path, monkeypatch):
    wanted_mod.clear_cache()
    shop = build(tmp_path, monkeypatch)
    shop.admin_id = add_user(shop.app, 'admin', admin=True)
    shop.player_id = add_user(shop.app, 'player')
    with shop.app.app_context():
        shop.key = generate_api_key()
    shop.auth = {'X-Api-Key': shop.key}
    yield shop
    wanted_mod.clear_cache()


def get(shop, path='/wanted', headers=None):
    return shop.client.get(BASE + path, headers=headers if headers is not None else shop.auth)


# --- Auth ---

@pytest.mark.parametrize('headers, status', [
    ({}, 401),
    ({'X-Api-Key': ''}, 401),
    ({'X-Api-Key': 'not-the-key'}, 401),
    (basic('admin', 'wrong-pass1'), 401),
    (basic('nobody'), 401),
    (basic('player'), 403),
    (basic('admin'), 200),
])
def test_credentials(shop, headers, status):
    for path in ('/', '/wanted'):
        response = get(shop, path, headers)
        assert response.status_code == status
        if status != 200:
            assert response.is_json and response.get_json()['error']


def test_the_key_works_and_a_rotated_key_does_not(shop):
    assert get(shop, '/').status_code == 200
    with shop.app.app_context():
        new_key = generate_api_key()
    assert get(shop, '/').status_code == 401
    assert get(shop, '/', {'X-Api-Key': new_key}).status_code == 200
    with shop.app.app_context():
        revoke_api_key()
        assert api_key_status()['configured'] is False
    assert get(shop, '/', {'X-Api-Key': new_key}).status_code == 401


def test_the_key_is_stored_hashed(shop):
    with shop.app.app_context():
        status = api_key_status()
        stored = db.session.execute(db.text('SELECT key_hash, hint FROM api_key')).one()
    assert shop.key not in stored
    assert stored.hint == shop.key[-4:] == status['hint']


def test_a_401_challenges_for_basic_auth(shop):
    response = get(shop, '/wanted', {})
    assert response.headers['WWW-Authenticate'].startswith('Basic')


def test_the_api_stays_locked_without_an_admin_account(tmp_path, monkeypatch):
    shop = build(tmp_path, monkeypatch)
    # With no admin the rest of the app is open; this API still wants its key.
    assert shop.client.get(BASE + '/wanted').status_code == 401
    with shop.app.app_context():
        key = generate_api_key()
    assert shop.client.get(BASE + '/', headers={'X-Api-Key': key}).status_code == 200


def test_handshake(shop):
    body = get(shop, '/').get_json()
    assert body['service'] == 'aluminiumfoil'
    assert body['api_version'] == 1
    assert set(body['features']) >= {'wanted', 'imported-hint'}
    assert body['app_version']
    # Same answer without the trailing slash.
    assert get(shop, '').get_json() == body


def test_an_unknown_endpoint_is_a_json_404(shop):
    response = get(shop, '/nope')
    assert response.status_code == 404 and response.is_json
    assert get(shop, '/nope', {}).status_code == 401


# --- The feed ---

def test_etag_and_not_modified(shop):
    first = get(shop)
    assert first.status_code == 200
    etag = first.headers['ETag']
    assert etag and first.get_json()['items'] == []

    again = get(shop, headers={**shop.auth, 'If-None-Match': etag})
    assert again.status_code == 304
    assert again.headers['ETag'] == etag
    assert again.get_data() == b''

    with shop.app.app_context():
        record_inventory(shop.player_id, [GAME])
    changed = get(shop, headers={**shop.auth, 'If-None-Match': etag})
    assert changed.status_code == 200
    assert changed.headers['ETag'] != etag
    assert [i['app_id'] for i in changed.get_json()['items']] == [GAME_UPDATE]


def test_unknown_while_titledb_is_unavailable(shop, monkeypatch):
    monkeypatch.setattr(wanted_mod, 'titledb_imported_at', lambda: None)
    response = get(shop)
    assert response.status_code == 503
    assert int(response.headers['Retry-After']) > 0
    assert 'items' not in response.get_json()


def test_unknown_before_the_first_titledb_import(tmp_path, monkeypatch):
    wanted_mod.clear_cache()
    shop = build(tmp_path, monkeypatch, titledb_loaded=False)
    with shop.app.app_context():
        key = generate_api_key()
    assert shop.client.get(BASE + '/wanted', headers={'X-Api-Key': key}).status_code == 503


def test_admin_basic_auth_reads_the_feed(shop):
    with shop.app.app_context():
        record_inventory(shop.player_id, [GAME])
    response = get(shop, headers=basic('admin'))
    assert response.status_code == 200
    assert response.get_json()['items'][0]['min_version'] == V2


# --- The import hint ---

@pytest.fixture
def library(shop):
    root = shop.tmp_path / 'games'
    (root / 'drop').mkdir(parents=True)
    outside = shop.tmp_path / 'elsewhere'
    outside.mkdir()
    for path in (root / 'drop' / 'Example Title [0100000000010800][v131072].nsp',
                 root / 'drop' / '.foilarr-1234.part',
                 root / 'drop' / '.hidden.nsp',
                 root / 'drop' / 'notes.txt',
                 outside / 'Example Release NSW-GRP.nsp'):
        path.write_bytes(b'x')
    os.symlink(outside / 'Example Release NSW-GRP.nsp', root / 'drop' / 'Escape.nsp')
    with shop.app.app_context():
        assert add_library_path_to_settings(str(root))[0]
    shop.root = root
    shop.outside = outside
    return shop


def post_imported(shop, paths, headers=None):
    return shop.client.post(BASE + '/imported', json={'paths': paths},
                            headers=headers if headers is not None else shop.auth)


def queued_files(shop):
    with shop.app.app_context():
        return [json.loads(t.input_json) for t in
                Task.query.filter_by(task_name='handle_file_added').order_by(Task.id)]


def test_a_library_file_is_queued_like_a_watcher_event(library):
    path = str(library.root / 'drop' / 'Example Title [0100000000010800][v131072].nsp')
    response = post_imported(library, [path])
    assert response.status_code == 200
    assert response.get_json() == {'queued': [path], 'ignored': []}
    assert queued_files(library) == [{'library_path': str(library.root), 'filepath': path}]


def test_everything_else_is_ignored_and_listed(library):
    root, outside = library.root, library.outside
    cases = {
        str(outside / 'Example Release NSW-GRP.nsp'): 'outside the library paths',
        str(root / 'drop' / '..' / '..' / 'elsewhere' / 'Example Release NSW-GRP.nsp'):
            'outside the library paths',
        str(root / 'drop' / 'Escape.nsp'): 'resolves outside the library',
        str(root / 'drop' / '.foilarr-1234.part'): 'not a library file',
        str(root / 'drop' / '.hidden.nsp'): 'not a library file',
        str(root / 'drop' / 'notes.txt'): 'not a library file',
        str(root / 'drop' / 'Missing [0100000000010000][v0].nsp'): 'no such file',
        str(root): 'outside the library paths',
        'drop/relative.nsp': 'not an absolute path',
        '': 'not a path',
        42: 'not a path',
    }
    response = post_imported(library, list(cases))
    assert response.status_code == 200
    body = response.get_json()
    assert body['queued'] == []
    assert {(i['path'], i['reason']) for i in body['ignored']} == set(cases.items())
    assert queued_files(library) == []


def test_dotdot_inside_the_library_is_normalised(library):
    path = str(library.root / 'drop' / '..' / 'drop' /
               'Example Title [0100000000010800][v131072].nsp')
    body = post_imported(library, [path]).get_json()
    expected = str(library.root / 'drop' / 'Example Title [0100000000010800][v131072].nsp')
    assert body['queued'] == [expected]


@pytest.mark.parametrize('body', [None, {}, {'paths': 'x'}, ['x']])
def test_a_malformed_hint_is_a_400(library, body):
    response = library.client.post(BASE + '/imported', json=body, headers=library.auth)
    assert response.status_code == 400 and response.is_json


def test_a_hint_needs_credentials(library):
    assert post_imported(library, [], headers={}).status_code == 401
    assert post_imported(library, [], headers=basic('player')).status_code == 403


# --- The contract's examples (08-interface.md, section 2) ---

# The contract's payload, names replaced with placeholders. Sphaira never sends installed
# versions, so this side reports `installed_version: null` where the example shows one.
CONTRACT_UPDATE_BASE = '0100E65002BB8000'
CONTRACT_EXAMPLE = {
    "generated_at": "2026-12-08T06:00:00Z",
    "items": [
        {
            "key": "0100E65002BB8800",
            "app_id": "0100E65002BB8800",
            "base_id": "0100E65002BB8000",
            "kind": "update",
            "min_version": 1310720,
            "name": "Example Farming Game",
            "content_name": None,
            "owned_version": 786432,
            "since": "2026-12-08T04:14:28Z",
            "sources": [
                {"type": "request", "request_id": 42, "user": "admin"},
                {"type": "inventory", "user": "admin", "installed_version": None},
            ],
        },
        {
            "key": "0100AD9012511019",
            "app_id": "0100AD9012511019",
            "base_id": "0100AD9012510000",
            "kind": "dlc",
            "min_version": None,
            "name": "Example Party Game",
            "content_name": "Example Custom Theme",
            "owned_version": None,
            "since": "2026-12-08T04:14:28Z",
            "sources": [{"type": "request", "request_id": 43, "user": "admin"}],
        },
    ],
}

ITEM_FIELDS = {'key': str, 'app_id': str, 'base_id': str, 'kind': str,
               'min_version': (int, type(None)), 'name': (str, type(None)),
               'content_name': (str, type(None)), 'owned_version': (int, type(None)),
               'since': str, 'sources': list}


def check_wanted_payload(payload):
    """The shape section 2 promises, field by field."""
    assert isinstance(payload['generated_at'], str) and payload['generated_at'].endswith('Z')
    keys = [item['key'] for item in payload['items']]
    assert len(keys) == len(set(keys)), 'one item per app id'
    for item in payload['items']:
        for name, kind in ITEM_FIELDS.items():
            assert isinstance(item[name], kind), (name, item)
        assert item['key'] == item['app_id']
        assert item['kind'] in ('base', 'update', 'dlc')
        assert (item['min_version'] is not None) == (item['kind'] == 'update')
        if item['kind'] != 'dlc':
            assert item['content_name'] is None
        datetime.datetime.strptime(item['since'], '%Y-%m-%dT%H:%M:%SZ')
        assert item['sources'], 'an item is wanted for at least one reason'
        for source in item['sources']:
            assert source['type'] in ('request', 'inventory')
            if source['type'] == 'request':
                assert isinstance(source['request_id'], int)


def test_the_contract_example_has_the_promised_shape():
    check_wanted_payload(CONTRACT_EXAMPLE)


def test_the_contract_example_is_what_the_feed_serves(tmp_path, monkeypatch):
    import titledb
    wanted_mod.clear_cache()
    monkeypatch.setattr('acquisition_helpers.TITLES_JSON', {
        CONTRACT_UPDATE_BASE: {'id': CONTRACT_UPDATE_BASE, 'name': 'Example Farming Game'},
        '0100AD9012510000': {'id': '0100AD9012510000', 'name': 'Example Party Game'},
        '0100AD9012511019': {'id': '0100AD9012511019', 'name': 'Example Custom Theme'},
    })
    monkeypatch.setattr('acquisition_helpers.VERSIONS_JSON', {
        CONTRACT_UPDATE_BASE: {'786432': '2021-01-01', '1310720': '2024-01-01'}})
    shop = build(tmp_path, monkeypatch)
    admin_id = add_user(shop.app, 'admin', admin=True)
    own(shop.app, '0100E65002BB8800', 786432)
    since = datetime.datetime(2026, 12, 8, 4, 14, 28)
    with shop.app.app_context():
        db.session.add_all([
            TitleRequest(id=42, user_id=admin_id, app_id='0100E65002BB8800', kind='update',
                         min_version=1310720, created_at=since, updated_at=since),
            TitleRequest(id=43, user_id=admin_id, app_id='0100AD9012511019', kind='dlc',
                         created_at=since, updated_at=since),
        ])
        db.session.commit()
        record_inventory(admin_id, [CONTRACT_UPDATE_BASE])
        from acquisition.models import ConsoleInventory
        ConsoleInventory.query.update({ConsoleInventory.first_seen_at: since})
        db.session.commit()
        key = generate_api_key()

    response = shop.client.get(BASE + '/wanted', headers={'X-Api-Key': key})
    assert response.status_code == 200
    payload = response.get_json()
    check_wanted_payload(payload)
    # The contract does not order the items; this side sorts them by app id.
    by_key = lambda items: sorted(items, key=lambda item: item['key'])  # noqa: E731
    assert by_key(payload['items']) == by_key(CONTRACT_EXAMPLE['items'])
    wanted_mod.clear_cache()


def test_the_shop_catch_all_does_not_swallow_the_api(shop_app):
    """On the real app, beside the shop's `/<path:path>` route."""
    for path in ('', '/', '/wanted', '/nope'):
        response = shop_app.client.get(BASE + path)
        assert response.status_code == 401 and response.is_json, path


# --- Basic auth reveals nothing about user names (review L9) ---

def test_an_unknown_user_and_a_wrong_password_look_the_same(shop):
    unknown = get(shop, '/wanted', basic('nobody'))
    wrong = get(shop, '/wanted', basic('admin', 'wrong-pass1'))
    assert unknown.status_code == wrong.status_code == 401
    assert unknown.get_json() == wrong.get_json() == {'error': 'Invalid username or password.'}
    assert 'nobody' not in unknown.get_data(as_text=True)


# --- Key rotation (review L10) ---

def test_rotating_leaves_exactly_one_key(shop):
    with shop.app.app_context():
        # A leftover second row, as two racing rotations could leave before.
        from acquisition.models import ApiKey
        db.session.add(ApiKey(id=7, key_hash='0' * 64, hint='0000'))
        db.session.commit()
        keys = [generate_api_key() for _ in range(3)]
        rows = db.session.execute(db.text('SELECT id, hint FROM api_key')).all()
    assert [tuple(r) for r in rows] == [(1, keys[-1][-4:])]
    assert get(shop, '/', {'X-Api-Key': keys[-1]}).status_code == 200
    assert get(shop, '/', {'X-Api-Key': keys[0]}).status_code == 401


# --- The service name (upstream fit) ---

def test_the_service_name_can_be_overridden(shop, monkeypatch):
    assert get(shop, '/').get_json()['service'] == 'aluminiumfoil'
    monkeypatch.setenv('OWNFOIL_ACQUISITION_SERVICE_NAME', 'ownfoil')
    assert get(shop, '/').get_json()['service'] == 'ownfoil'


# --- Body size (review M2) ---

def test_an_oversized_hint_is_refused(shop):
    body = json.dumps({'paths': ['x' * (2 * 1024 * 1024)]})
    response = shop.client.post(BASE + '/imported', data=body, content_type='application/json',
                                headers=shop.auth)
    assert response.status_code == 413


def test_an_oversized_graphql_body_is_refused(shop):
    query = '{ apps(owned: true) { total } }'
    body = json.dumps({'query': query, 'variables': {'pad': 'x' * (3 * 1024 * 1024)}})
    response = shop.client.post('/api/graphql', data=body, content_type='application/json',
                                headers=basic('player'))
    assert response.status_code == 413


def test_other_routes_keep_no_body_limit(shop):
    """Only the JSON routes this package reads are capped; uploads elsewhere are not."""
    from flask import request as flask_request
    with shop.app.test_request_context('/api/upload', method='POST'):
        shop.app.preprocess_request()
        assert flask_request.max_content_length is None
