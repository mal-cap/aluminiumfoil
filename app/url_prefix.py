"""Serving Ownfoil below a URL prefix, e.g. https://example.com/ownfoil behind a reverse proxy.

The prefix is set with the OWNFOIL_URL_PREFIX environment variable (URL_PREFIX is accepted
too). PrefixMiddleware moves it from PATH_INFO to SCRIPT_NAME, which is where WSGI keeps the
path an application is mounted at, so everything Flask derives from the request follows it:
url_for, request.script_root, redirects, static files and the login redirect.

Requests that do not start with the prefix get a 404. The proxy only forwards the prefix, so
those come from someone reaching the port directly or from a proxy that strips the prefix
before forwarding. A redirect would turn the latter into an endless redirect loop; a 404 that
names the prefix points at the problem instead.

Paths the API hands to shop clients (downloadUrl, image urls, Tinfoil's file urls) stay
relative to the shop root, without the prefix: clients join them onto the address they were
given, which already ends in it. The web UI does the same with its <meta name="base-path">.
"""
import os
import re

from werkzeug.wrappers import Response

ENV_VARS = ('OWNFOIL_URL_PREFIX', 'URL_PREFIX')

# The prefix the application is mounted at, for code with no request to read it from.
_mounted = ''

# One or more path segments of unreserved URL characters: nothing that needs escaping, and
# no query or fragment.
_VALID_PREFIX = re.compile(r'(?:/[A-Za-z0-9._~-]+)+')


def normalize_url_prefix(value):
    """The prefix as '/one/or/more' segments, or '' for none. Raises ValueError if unusable.

    Forgiving about slashes, since the value is typed by hand: 'ownfoil', '/ownfoil/' and
    '/ownfoil' are the same prefix, and '' or '/' mean the application root.
    """
    prefix = (value or '').strip().strip('/')
    if not prefix:
        return ''
    prefix = '/' + prefix
    segments = prefix.split('/')[1:]
    if not _VALID_PREFIX.fullmatch(prefix) or any(s in ('', '.', '..') for s in segments):
        raise ValueError(f'Invalid URL prefix {value!r}: expected a path such as /ownfoil, '
                         'made of letters, digits and -._~ separated by single slashes.')
    return prefix


def url_prefix_from_env(environ=None):
    """The configured prefix, normalised. The first of ENV_VARS that is set wins."""
    environ = os.environ if environ is None else environ
    for name in ENV_VARS:
        if name in environ:
            return normalize_url_prefix(environ[name])
    return ''


class PrefixMiddleware:
    """WSGI middleware mounting an application at a fixed path prefix.

    With no prefix it passes every request straight through, so an unprefixed install runs
    exactly as it would without it.
    """

    def __init__(self, app, prefix=''):
        self.app = app
        self.prefix = normalize_url_prefix(prefix)

    def __call__(self, environ, start_response):
        prefix = self.prefix
        if not prefix:
            return self.app(environ, start_response)

        path = environ.get('PATH_INFO', '')
        if path != prefix and not path.startswith(prefix + '/'):
            return self.outside(environ, start_response)

        environ['SCRIPT_NAME'] = environ.get('SCRIPT_NAME', '').rstrip('/') + prefix
        # The bare prefix is the shop root: clients address it with or without a slash.
        environ['PATH_INFO'] = path[len(prefix):] or '/'
        return self.app(environ, start_response)

    def outside(self, environ, start_response):
        """A request for a path the application is not mounted at."""
        response = Response(f'Not Found: this server is available under {self.prefix}/\n',
                            status=404, mimetype='text/plain')
        return response(environ, start_response)


def configure_url_prefix(app, prefix):
    """Mount a Flask app at `prefix` ('' for the root), returning the normalised prefix.

    Installs PrefixMiddleware on first use and updates it after, so it can be called again,
    as the tests do. The session and remember-me cookies are scoped to the prefix, so they
    don't collide with other applications' cookies on the same host. That is not isolation:
    pages on the same origin can still read and use them.
    """
    global _mounted
    prefix = normalize_url_prefix(prefix)
    _mounted = prefix
    if not isinstance(app.wsgi_app, PrefixMiddleware):
        app.wsgi_app = PrefixMiddleware(app.wsgi_app)
    app.wsgi_app.prefix = prefix
    # SCRIPT_NAME is set per request, so APPLICATION_ROOT stays '/'; only the cookies need
    # telling. None is Flask's own default, a session cookie for the whole host.
    app.config['SESSION_COOKIE_PATH'] = prefix or None
    app.config['REMEMBER_COOKIE_PATH'] = prefix or '/'
    return prefix


def mounted_prefix():
    """The prefix configure_url_prefix last mounted the application at, '' for the root."""
    return _mounted


def address_with_prefix(address, prefix):
    """A shop address a client is told to use, e.g. the remote host, with the prefix added.

    The configured remote host is a bare host[:port] - Tinfoil's host verification compares
    it with the Host header - so the mount point is added here. An address that already
    carries a path is left as it is.
    """
    if not address or not prefix or '/' in address.split('://', 1)[-1].rstrip('/'):
        return address
    return address.rstrip('/') + prefix
