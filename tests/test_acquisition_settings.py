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
        {'auto_want_updates': False}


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
