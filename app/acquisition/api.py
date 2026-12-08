"""`/api/acquisition/v1`: the wanted feed a downloader polls, and its import hint.

The contract lives in the notes as `08-interface.md`. In short: every endpoint takes
`X-Api-Key` (or Basic auth for an admin, for curl), and answers a missing or wrong
credential with a JSON 401 - never a login redirect, never a 200 with an error in it.

Unlike the rest of the app this stays locked while no admin account exists: a downloader
is configured with a key, and a fresh install has no reason to serve one anonymously.

Basic auth answers a wrong password and an unknown user alike. Failed attempts are not
rate limited: the app has no failure counter to reuse, and behind a reverse proxy the
client address is only what X-Forwarded-For claims. Prefer the key, and limit at the
proxy if the API is reachable from the internet.
"""
import logging
import secrets

from flask import Blueprint, Response, jsonify, request
from werkzeug.security import check_password_hash, generate_password_hash

from auth import basic_auth
from constants import APP_VERSION
from settings import get_library_paths

from . import API_VERSION, service_name
from .apikeys import verify_api_key
from .imports import MAX_PATHS, queue_imported
from .wanted import TitleDBUnavailable, current_wanted

logger = logging.getLogger('main')

API_PREFIX = f'/api/acquisition/v{API_VERSION}'
FEATURES = ['wanted', 'imported-hint']

# Seconds a client should wait before asking again while titledb is unavailable.
RETRY_AFTER = 120

api_blueprint = Blueprint('acquisition_api', __name__, url_prefix=API_PREFIX)


def _error(status, message):
    response = jsonify({'error': message})
    response.status_code = status
    if status == 401:
        response.headers['WWW-Authenticate'] = 'Basic realm="Ownfoil acquisition API"'
    return response


_dummy_hash = []


def _spend_a_password_check(password):
    """Verify against a throwaway hash: an unknown user costs what a wrong password does."""
    if not _dummy_hash:
        _dummy_hash.append(generate_password_hash(secrets.token_hex(16), method='scrypt'))
    check_password_hash(_dummy_hash[0], password or '')


@api_blueprint.before_request
def _authenticate():
    key = request.headers.get('X-Api-Key')
    if key is not None:
        if verify_api_key(key):
            return None
        return _error(401, 'Invalid API key.')
    if request.authorization is not None:
        success, error, user = basic_auth(request)
        if not success:
            if user is None:
                _spend_a_password_check(request.authorization.password)
            # One answer for an unknown user and a wrong password, so neither the
            # message nor the time taken says which user names exist.
            return _error(401, 'Invalid username or password.')
        if not user.has_admin_access():
            return _error(403, f'User {user.user} is not an admin.')
        return None
    return _error(401, 'Missing X-Api-Key header.')


@api_blueprint.get('/')
def handshake():
    return jsonify({'service': service_name(), 'api_version': API_VERSION,
                    'app_version': APP_VERSION, 'features': FEATURES})


@api_blueprint.get('/wanted')
def wanted():
    try:
        result = current_wanted()
    except TitleDBUnavailable:
        response = _error(503, 'TitleDB is unavailable or being rebuilt, so what is '
                               'wanted is unknown. Retry later.')
        response.headers['Retry-After'] = str(RETRY_AFTER)
        return response

    if request.if_none_match.contains(result.etag):
        response = Response(status=304)
    else:
        response = jsonify({'generated_at': result.generated_at, 'items': result.items})
    response.set_etag(result.etag)
    # Revalidate every time: the list changes whenever the library does.
    response.headers['Cache-Control'] = 'no-cache'
    return response


@api_blueprint.post('/imported')
def imported():
    import tasks as tasks_mod

    body = request.get_json(silent=True)
    paths = body.get('paths') if isinstance(body, dict) else None
    if not isinstance(paths, list):
        return _error(400, 'Expected a JSON body {"paths": [...]}.')
    if len(paths) > MAX_PATHS:
        return _error(400, f'At most {MAX_PATHS} paths per request.')

    queued, ignored = queue_imported(paths, get_library_paths(), tasks_mod.enqueue_task)
    if queued:
        logger.info(f'Acquisition: queued {len(queued)} imported file(s) for identification')
    return jsonify({'queued': queued, 'ignored': ignored})


@api_blueprint.route('/<path:rest>', methods=['GET', 'POST', 'PUT', 'PATCH', 'DELETE'])
def unknown_endpoint(rest):
    # Without this the shop's catch-all route would answer with a redirect to the UI.
    return _error(404, f'No endpoint {API_PREFIX}/{rest}.')
