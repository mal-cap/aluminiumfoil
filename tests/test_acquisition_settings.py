"""Settings -> Acquisition: the API key and the update auto-want toggle."""
import pytest

from capture.fixture import PASSWORDS
from settings import get_settings


def login(shop_app, user):
    shop_app.client.post('/login', data={'user': user, 'password': PASSWORDS[user]})


def test_the_toggle_defaults_on_and_saves(shop_app):
    login(shop_app, 'admin')
    assert get_settings()['acquisition']['auto_want_updates'] is True
    response = shop_app.client.post('/api/settings/acquisition',
                                    json={'auto_want_updates': False})
    assert response.get_json() == {'success': True, 'errors': []}
    assert get_settings()['acquisition']['auto_want_updates'] is False
    assert shop_app.client.get('/api/settings').get_json()['acquisition'] == \
        {'auto_want_updates': False, 'max_open_requests': 200}


@pytest.mark.parametrize('body', [{'auto_want_updates': 'yes'}, ['x']])
def test_the_toggle_is_validated(shop_app, body):
    login(shop_app, 'admin')
    response = shop_app.client.post('/api/settings/acquisition', json=body)
    assert response.get_json()['success'] is False
    assert get_settings()['acquisition']['auto_want_updates'] is True


def test_the_key_is_shown_once_and_never_again(shop_app):
    login(shop_app, 'admin')
    assert shop_app.client.get('/api/settings/acquisition/api_key').get_json()['configured'] \
        is False

    created = shop_app.client.post('/api/settings/acquisition/api_key', json={}).get_json()
    key = created['key']
    assert created['configured'] is True and created['hint'] == key[-4:]

    status = shop_app.client.get('/api/settings/acquisition/api_key').get_json()
    assert 'key' not in status and status['hint'] == key[-4:]
    assert key not in shop_app.client.get('/api/settings').get_data(as_text=True)
    assert shop_app.client.get('/api/acquisition/v1/', headers={'X-Api-Key': key}) \
        .status_code == 200

    revoked = shop_app.client.delete('/api/settings/acquisition/api_key').get_json()
    assert revoked['configured'] is False
    assert shop_app.client.get('/api/acquisition/v1/', headers={'X-Api-Key': key}) \
        .status_code == 401


def test_generating_a_key_wants_json(shop_app):
    login(shop_app, 'admin')
    assert shop_app.client.post('/api/settings/acquisition/api_key').status_code == 415


@pytest.mark.parametrize('method, path', [
    ('post', '/api/settings/acquisition'),
    ('get', '/api/settings/acquisition/api_key'),
    ('post', '/api/settings/acquisition/api_key'),
    ('delete', '/api/settings/acquisition/api_key'),
    ('get', '/admin/acquisition'),
])
def test_admin_only(shop_app, method, path):
    login(shop_app, 'shopper')
    response = getattr(shop_app.client, method)(path, json={})
    assert response.status_code == 403


def test_the_page_renders_with_prefix_safe_urls(shop_app):
    login(shop_app, 'admin')
    page = shop_app.client.get('/admin/acquisition',
                               environ_overrides={'SCRIPT_NAME': '/foil'}).get_data(as_text=True)
    assert '"/foil/api/settings/acquisition/api_key"' in page
    assert '/foil/api/acquisition/v1/wanted' in page
    assert 'href="/foil/admin/acquisition"' in page


@pytest.mark.parametrize('value', [-1, 100001, 1.5, '10', True, None])
def test_the_request_cap_is_validated(shop_app, value):
    login(shop_app, 'admin')
    response = shop_app.client.post('/api/settings/acquisition',
                                    json={'max_open_requests': value})
    assert response.get_json()['success'] is False
    assert get_settings()['acquisition']['max_open_requests'] == 200


def test_the_request_cap_saves(shop_app):
    login(shop_app, 'admin')
    response = shop_app.client.post('/api/settings/acquisition', json={'max_open_requests': 0})
    assert response.get_json()['success'] is True
    assert get_settings()['acquisition']['max_open_requests'] == 0


# --- Cross-site and content-type guards (review M3) ---

def test_settings_want_a_json_body(shop_app):
    login(shop_app, 'admin')
    response = shop_app.client.post('/api/settings/acquisition',
                                    data='auto_want_updates=false',
                                    content_type='application/x-www-form-urlencoded')
    assert response.status_code == 415
    assert get_settings()['acquisition']['auto_want_updates'] is True


@pytest.mark.parametrize('headers', [
    {'Sec-Fetch-Site': 'cross-site'},
    {'Sec-Fetch-Site': 'same-site'},          # a sibling subdomain is another origin
    {'Origin': 'https://evil.example'},
    {'Origin': 'null'},
])
@pytest.mark.parametrize('method, path, body', [
    ('post', '/api/settings/acquisition', {'auto_want_updates': False}),
    ('post', '/api/settings/acquisition/api_key', {}),
    ('delete', '/api/settings/acquisition/api_key', None),
    ('post', '/api/requests', {'app_id': '0100000000010000'}),
])
def test_cross_site_writes_are_refused(shop_app, headers, method, path, body):
    login(shop_app, 'admin')
    response = getattr(shop_app.client, method)(path, json=body, headers=headers)
    assert response.status_code == 403
    assert 'Cross-site' in response.get_json()['error']
    assert get_settings()['acquisition']['auto_want_updates'] is True


@pytest.mark.parametrize('headers', [
    {},                                       # not a browser, e.g. curl
    {'Sec-Fetch-Site': 'same-origin'},
    {'Origin': 'http://localhost'},           # the test client's own host
])
def test_same_origin_writes_go_through(shop_app, headers):
    login(shop_app, 'admin')
    response = shop_app.client.post('/api/settings/acquisition',
                                    json={'auto_want_updates': False}, headers=headers)
    assert response.get_json()['success'] is True


def test_reads_are_not_checked(shop_app):
    login(shop_app, 'admin')
    response = shop_app.client.get('/api/settings/acquisition/api_key',
                                   headers={'Sec-Fetch-Site': 'cross-site'})
    assert response.status_code == 200


# --- The key response and the page (review L10) ---

def test_a_new_key_is_never_cached(shop_app):
    login(shop_app, 'admin')
    response = shop_app.client.post('/api/settings/acquisition/api_key', json={})
    assert response.headers['Cache-Control'] == 'no-store'


def test_the_page_builds_addresses_from_the_browser_s_origin(shop_app):
    """Behind a proxy the server sees its own side: an internal host, or plain http."""
    internal = 'http://internal:8465'
    shop_app.client.post('/login', data={'user': 'admin', 'password': PASSWORDS['admin']},
                         base_url=internal)
    page = shop_app.client.get('/admin/acquisition', base_url=internal).get_data(as_text=True)
    assert 'id="apiKeyStatus"' in page
    assert 'internal:8465' not in page
    assert 'window.location.origin' in page
