"""Mark the session and remember-me cookies `Secure` whenever the request came over HTTPS.

Ownfoil is often reached over plain http on a LAN and over https through a reverse proxy,
so a fixed SESSION_COOKIE_SECURE would break one or the other. Instead each cookie gets
`Secure` when the request it answers is HTTPS: TLS to the server itself, Gunicorn's
`wsgi.url_scheme` from a trusted proxy (forwarded_allow_ips), or the proxy's
`X-Forwarded-Proto: https` as the shop clients already read it. A spoofed header can
only add `Secure` to the spoofer's own cookie, so trusting it here costs nothing.

Both cookies are also `SameSite=Lax` explicitly, rather than left to browser defaults.
"""
import re

from flask import has_request_context, request
from flask.sessions import SecureCookieSessionInterface

_HAS_SECURE = re.compile(r';\s*secure\s*(?:;|$)', re.IGNORECASE)


def request_is_https():
    """Did the browser reach us over HTTPS, directly or through a reverse proxy?"""
    if request.is_secure:
        return True
    proto = request.headers.get('X-Forwarded-Proto', '').split(',')[0].strip().lower()
    return proto == 'https'


class SessionInterface(SecureCookieSessionInterface):
    """The default signed-cookie session, `Secure` on HTTPS requests."""

    def get_cookie_secure(self, app):
        return bool(super().get_cookie_secure(app)) or \
            (has_request_context() and request_is_https())


def _secure_set_cookies(response):
    """Add `Secure` to every cookie set on a response to an HTTPS request.

    Registered before Flask-Login's own after_request hook, so it runs after it and
    sees the remember-me cookie. The session cookie is set later still, by
    SessionInterface.
    """
    if not request_is_https():
        return response
    cookies = response.headers.getlist('Set-Cookie')
    if cookies:
        response.headers.setlist('Set-Cookie', [
            cookie if _HAS_SECURE.search(cookie) else cookie + '; Secure'
            for cookie in cookies])
    return response


def configure_secure_cookies(app):
    """Install on a Flask app. Call before Flask-Login's init_app (see above)."""
    app.session_interface = SessionInterface()
    # Flask's default config holds None for it, so setdefault would not do.
    if app.config.get('SESSION_COOKIE_SAMESITE') is None:
        app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
    app.config.setdefault('REMEMBER_COOKIE_SAMESITE', 'Lax')
    app.after_request(_secure_set_cookies)
