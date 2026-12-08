"""The Requests page, the acquisition settings page, and the JSON they are built on.

Every URL here is built with url_for in the templates, so the app keeps working under
a URL prefix. State-changing endpoints take JSON only (or DELETE), which a cross-site
form cannot send - the app has no CSRF tokens, and this keeps it that way.
"""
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


def _json_error(status, message):
    response = jsonify({'success': False, 'error': message})
    response.status_code = status
    return response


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

@views_blueprint.get('/api/requests')
def list_requests_api():
    error, user, is_admin = _caller()
    if error:
        return error
    items = _wanted_items()
    return jsonify({
        'titledb_available': items is not None,
        'can_admin': is_admin,
        'can_request': user is not None or not admin_account_created(),
        'requests': describe_requests(all_requests(), user, is_admin),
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
    return jsonify(overview)


# --- Settings ---

@views_blueprint.post('/api/settings/acquisition')
@access_required('admin')
def set_acquisition_settings_api():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({'success': False, 'errors': [
            {'path': 'acquisition', 'error': 'Expected a JSON body.'}]})
    if 'auto_want_updates' in data and not isinstance(data['auto_want_updates'], bool):
        return jsonify({'success': False, 'errors': [
            {'path': 'acquisition/auto_want_updates', 'error': 'Must be true or false.'}]})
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
    return jsonify({'success': True, 'key': key, **api_key_status()})


@views_blueprint.delete('/api/settings/acquisition/api_key')
@access_required('admin')
def revoke_api_key_api():
    revoke_api_key()
    return jsonify({'success': True, **api_key_status()})
