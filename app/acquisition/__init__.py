"""Requests, the console inventory and the wanted feed.

Everything a downloader needs to know about what the library should hold next, and
nothing about how to get it: this package never downloads. It keeps three things:

- requests users make for a game, an update or a DLC (`models.TitleRequest`);
- what each user's console reports as installed, read off the catalogue queries
  Sphaira already sends (`inventory`);
- the wanted list derived from both and the library (`wanted`), served to a
  downloader over `/api/acquisition/v1` (`api`).
"""

import os

from flask import jsonify, request

# Names the service in the acquisition API handshake, so a downloader can tell which
# implementation of the contract it is talking to. The downloader checks it, so the
# default is the contract's; OWNFOIL_ACQUISITION_SERVICE_NAME overrides it, which is
# how another build (upstream Ownfoil, say) can answer with its own name unpatched.
DEFAULT_SERVICE_NAME = 'aluminiumfoil'


def service_name(environ=None):
    environ = os.environ if environ is None else environ
    return (environ.get('OWNFOIL_ACQUISITION_SERVICE_NAME') or '').strip() \
        or DEFAULT_SERVICE_NAME

API_VERSION = 1

# The largest body the acquisition endpoints read: JSON of a few ids or paths.
MAX_JSON_BODY = 1024 * 1024
# The GraphQL endpoint carries Sphaira's inventory lists, which this package listens to:
# about 2,000 ids of 19 bytes at most for a real console.
MAX_GRAPHQL_BODY = 2 * 1024 * 1024
_GRAPHQL_PATH = '/api/graphql'
_BLUEPRINTS = ('acquisition', 'acquisition_api')


def _body_limit():
    """The body size limit for this request, or None to leave it as the app has it."""
    if request.blueprint in _BLUEPRINTS:
        return MAX_JSON_BODY
    if request.path == _GRAPHQL_PATH:
        return MAX_GRAPHQL_BODY
    return None


def _limit_request_body():
    """Cap the body of the JSON routes this package reads, and only those.

    The rest of the app keeps no limit: clients upload and stream large files through it.
    """
    limit = _body_limit()
    if limit is None:
        return None
    # Werkzeug enforces it on read, which also covers a body with no Content-Length.
    request.max_content_length = limit
    if request.content_length is not None and request.content_length > limit:
        response = jsonify({'error': f'Request body over {limit} bytes.'})
        response.status_code = 413
        return response
    return None


def init_app(app):
    """Register the acquisition routes, task and realtime topic on an app.

    Imported here rather than at module level: `db` imports the models from this
    package, and the routes and tasks import `db` back.
    """
    from . import events, tasks  # noqa: F401 - register the realtime topic and the task
    from .api import api_blueprint
    from .views import views_blueprint

    app.before_request(_limit_request_body)
    app.register_blueprint(api_blueprint)
    app.register_blueprint(views_blueprint)
