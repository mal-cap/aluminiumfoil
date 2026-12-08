"""The session and remember-me cookies are `Secure` on HTTPS requests (review M3).

Ownfoil is reached over plain http on a LAN and over https through a reverse proxy, so
the flag follows each request rather than a fixed setting.
"""
import pytest

import fixture


def log_in(client, **kwargs):
    response = client.post("/login", data={"user": "admin", "password": fixture.PASSWORDS["admin"],
                                           "remember": "on"}, **kwargs)
    assert response.status_code == 302
    return response.headers.getlist("Set-Cookie")


def by_name(cookies):
    return {cookie.split("=", 1)[0]: cookie for cookie in cookies}


@pytest.mark.parametrize("kwargs", [
    {"base_url": "https://localhost"},
    # Behind a proxy terminating TLS, as Gunicorn's forwarded_allow_ips or the header shows.
    {"headers": {"X-Forwarded-Proto": "https"}},
], ids=["https", "forwarded"])
def test_cookies_are_secure_over_https(shop_app, kwargs):
    cookies = by_name(log_in(shop_app.client, **kwargs))
    assert set(cookies) >= {"session", "remember_token"}
    for name in ("session", "remember_token"):
        assert "; Secure" in cookies[name], cookies[name]
        assert "SameSite=Lax" in cookies[name], cookies[name]
        assert "HttpOnly" in cookies[name], cookies[name]


def test_cookies_stay_usable_over_plain_http(shop_app):
    """A LAN install over http still needs its cookies sent back."""
    cookies = by_name(log_in(shop_app.client))
    for name in ("session", "remember_token"):
        assert "Secure" not in cookies[name]
        assert "SameSite=Lax" in cookies[name]


def test_logging_out_over_https_clears_with_secure_cookies(shop_app):
    log_in(shop_app.client, base_url="https://localhost")
    response = shop_app.client.get("/logout", base_url="https://localhost")
    for cookie in response.headers.getlist("Set-Cookie"):
        assert "; Secure" in cookie
