"""The Requests page, the acquisition settings page, and the JSON they are built on.

Every URL here is built with url_for in the templates, so the app keeps working under
a URL prefix. State-changing endpoints take JSON only (or DELETE), which a cross-site
form cannot send - the app has no CSRF tokens, and this keeps it that way. On top of
that, a browser that says the request comes from another site (`Sec-Fetch-Site`, or
failing that `Origin`) is refused outright.

Neither stops a page served from the *same* origin: an app sharing the host name
behind the same proxy can script this one. Give it a host name of its own for that.

Requests are private to their requester: a non-admin sees only their own, and the
users behind other reasons something is wanted are blanked. An anonymous caller on a
public shop sees none.
"""
from urllib.parse import urlsplit

from flask import Blueprint, jsonify, render_template, request

from auth import access_required, admin_account_created, resolve_shop_caller
from settings import get_settings

from .api import API_PREFIX
from .apikeys import api_key_status, generate_api_key, revoke_api_key
from .ids import InvalidAppId, base_id, normalize_app_id
from .settings import set_acquisition_settings
from .title_requests import (
    RequestError, all_requests, create_request, delete_request, deny_request,
    describe_requests, title_overview,
)
from .wanted import TitleDBUnavailable, current_wanted

views_blueprint = Blueprint('acquisition', __name__)

MAX_OPEN_REQUESTS_SETTING = 100000


def _json_error(status, message):
    response = jsonify({'success': False, 'error': message})
    response.status_code = status
    return response


# Methods a cross-site page must not be able to make the browser send here.
_STATE_CHANGING = {'POST', 'PUT', 'PATCH', 'DELETE'}
_SAME_SITE_FETCH = {'same-origin', 'none'}


def _cross_site():
    """True if a browser says this request comes from a page of another origin."""
    fetch_site = request.headers.get('Sec-Fetch-Site')
    if fetch_site is not None:
        return fetch_site.lower() not in _SAME_SITE_FETCH
    origin = request.headers.get('Origin')
    if origin is None:
        return False  # not a browser, or one too old to say: the JSON-only rule applies
    return origin == 'null' or urlsplit(origin).netloc.lower() != request.host.lower()


@views_blueprint.before_request
def _refuse_cross_site_writes():
    if request.method in _STATE_CHANGING and _cross_site():
        return _json_error(403, 'Cross-site requests are not accepted.')
    return None


def _caller():
    """(error response or None, user, is_admin) for a shop-level JSON endpoint."""
    success, error, user = resolve_shop_caller(request)
    if not success:
        return _json_error(403 if user else 401, error), None, False
    is_admin = not admin_account_created() or (user is not None and user.has_admin_access())
    return None, user, is_admin


def _wanted_items():
    try:
        return current_wanted().items
    except TitleDBUnavailable:
        return None


# --- Pages ---

def _requests_page():
    return render_template('acquisition/requests.html', title='Requests',
                           admin_account_created=admin_account_created())


@access_required('shop', 'admin')
def _requests_page_auth():
    return _requests_page()


@views_blueprint.route('/requests')
def requests_page():
    """Gated like the library: open on a public shop, shop access otherwise."""
    if not get_settings()['shop']['public']:
        return _requests_page_auth()
    return _requests_page()


@views_blueprint.route('/admin/acquisition')
@access_required('admin')
def acquisition_settings_page():
    return render_template('acquisition/settings.html', title='Acquisition',
                           api_prefix=API_PREFIX,
                           admin_account_created=admin_account_created())


# --- Requests ---

def _anonymous(user):
    """An anonymous caller while accounts exist: a public shop's visitor."""
    return user is None and admin_account_created()


def _redact(item, user):
    """A wanted item as a non-admin sees it: other people's sources keep no user name."""
    name = user.user if user is not None else None
    return {**item, 'sources': [
        source if name is not None and source.get('user') == name
        else {**source, 'user': None}
        for source in item['sources']]}


def _mine(item, user):
    return user is not None and any(s.get('user') == user.user for s in item['sources'])


@views_blueprint.get('/api/requests')
def list_requests_api():
    error, user, is_admin = _caller()
    if error:
        return error
    items = _wanted_items()
    if _anonymous(user):
        return jsonify({'titledb_available': items is not None, 'can_admin': False,
                        'can_request': False, 'requests': [], 'wanted': {},
                        'automatic': []})
    if is_admin:
        rows = all_requests()
    else:
        rows = all_requests(user.id)
        own_apps = {row.app_id for row in rows}
        items = None if items is None else [
            _redact(item, user) for item in items
            if item['app_id'] in own_apps or _mine(item, user)]
    return jsonify({
        'titledb_available': items is not None,
        'can_admin': is_admin,
        'can_request': user is not None or not admin_account_created(),
        'requests': describe_requests(rows, user, is_admin),
        # Why each app is wanted, requests included, keyed by app id.
        'wanted': {item['app_id']: item for item in items or ()},
        # Wanted for no request of anyone's: installed games' updates.
        'automatic': [item for item in items or ()
                      if not any(s['type'] == 'request' for s in item['sources'])],
    })


@views_blueprint.post('/api/requests')
def create_request_api():
    error, user, is_admin = _caller()
    if error:
        return error
    if user is None and admin_account_created():
        return _json_error(401, 'Log in to make a request.')
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return _json_error(400, 'Expected a JSON body.')
    try:
        row, created = create_request(user, data.get('app_id'), data.get('min_version'),
                                      data.get('note'), is_admin=is_admin)
    except RequestError as e:
        return _json_error(e.status, e.message)
    [described] = describe_requests([row], user, is_admin)
    response = jsonify({'success': True, 'created': created, 'request': described})
    response.status_code = 201 if created else 200
    return response


@views_blueprint.post('/api/requests/<int:request_id>/deny')
def deny_request_api(request_id):
    error, user, is_admin = _caller()
    if error:
        return error
    if not is_admin:
        return _json_error(403, 'Only an admin can deny a request.')
    if not request.is_json:
        return _json_error(415, 'Expected a JSON body.')
    try:
        deny_request(request_id)
    except RequestError as e:
        return _json_error(e.status, e.message)
    return jsonify({'success': True})


@views_blueprint.delete('/api/requests/<int:request_id>')
def delete_request_api(request_id):
    error, user, is_admin = _caller()
    if error:
        return error
    try:
        delete_request(request_id, user, is_admin)
    except RequestError as e:
        return _json_error(e.status, e.message)
    return jsonify({'success': True})


@views_blueprint.get('/api/requests/title/<title_id>')
def title_requests_api(title_id):
    error, user, is_admin = _caller()
    if error:
        return error
    try:
        base = base_id(normalize_app_id(title_id))
    except InvalidAppId as e:
        return _json_error(404, str(e))
    overview = title_overview(base, _wanted_items(), user, is_admin)
    overview['can_request'] = user is not None or not admin_account_created()
    if _anonymous(user):
        overview['requests'], overview['wanted'] = [], {}
    elif not is_admin:
        overview['requests'] = [r for r in overview['requests'] if r['mine']]
        overview['wanted'] = {app_id: _redact(item, user)
                              for app_id, item in overview['wanted'].items()}
    return jsonify(overview)


# --- Settings ---

@views_blueprint.post('/api/settings/acquisition')
@access_required('admin')
def set_acquisition_settings_api():
    if not request.is_json:
        return _json_error(415, 'Expected a JSON body.')
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({'success': False, 'errors': [
            {'path': 'acquisition', 'error': 'Expected a JSON body.'}]})
    if 'auto_want_updates' in data and not isinstance(data['auto_want_updates'], bool):
        return jsonify({'success': False, 'errors': [
            {'path': 'acquisition/auto_want_updates', 'error': 'Must be true or false.'}]})
    if 'max_open_requests' in data:
        limit = data['max_open_requests']
        if isinstance(limit, bool) or not isinstance(limit, int) \
                or not 0 <= limit <= MAX_OPEN_REQUESTS_SETTING:
            return jsonify({'success': False, 'errors': [
                {'path': 'acquisition/max_open_requests',
                 'error': f'Must be a whole number from 0 (no limit) to '
                          f'{MAX_OPEN_REQUESTS_SETTING}.'}]})
    set_acquisition_settings(data)
    return jsonify({'success': True, 'errors': []})


@views_blueprint.get('/api/settings/acquisition/api_key')
@access_required('admin')
def api_key_status_api():
    return jsonify(api_key_status())


@views_blueprint.post('/api/settings/acquisition/api_key')
@access_required('admin')
def generate_api_key_api():
    if not request.is_json:
        return _json_error(415, 'Expected a JSON body.')
    key = generate_api_key()
    response = jsonify({'success': True, 'key': key, **api_key_status()})
    # Shown once: no cache, browser or proxy, may keep a copy.
    response.headers['Cache-Control'] = 'no-store'
    return response


@views_blueprint.delete('/api/settings/acquisition/api_key')
@access_required('admin')
def revoke_api_key_api():
    revoke_api_key()
    return jsonify({'success': True, **api_key_status()})
