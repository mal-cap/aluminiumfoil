"""Where /login sends a user afterwards: only somewhere in this app (review L6).

`next` is taken from the query string (GET, already logged in) or the form (POST), so
anyone can put a link to /login?next=https://evil.example in front of a user. Only a path
below the app's root, its URL prefix included, is followed; anything else lands on the
library.
"""
import pytest
from urllib.parse import quote

import fixture

PREFIX = "/ownfoil"


@pytest.fixture(params=["", PREFIX], ids=["root", "prefixed"])
def url_prefix(request):
    return request.param


OFF_SITE = [
    "https://evil.example/",
    "http://evil.example",
    "//evil.example/",
    "/\\evil.example",
    "\\\\evil.example",
    "///evil.example",
    "javascript:alert(1)",
    "evil.example",
    "/\t/evil.example",    # browsers strip the tab, leaving //evil.example
]


def log_in(client, next_url=""):
    return client.post("/login", data={"user": "admin", "password": fixture.PASSWORDS["admin"],
                                       "next": next_url})


def landing(shop_app, response):
    assert response.status_code == 302, response.get_data(as_text=True)
    return response.location


@pytest.mark.parametrize("next_url", OFF_SITE)
def test_logging_in_never_leaves_the_site(shop_app, next_url):
    assert landing(shop_app, log_in(shop_app.client, next_url)) == f"{shop_app.url_prefix}/"


@pytest.mark.parametrize("next_url", OFF_SITE)
def test_a_logged_in_visit_never_leaves_the_site(shop_app, next_url):
    log_in(shop_app.client)
    response = shop_app.client.get(f"/login?next={quote(next_url, safe='')}")
    assert landing(shop_app, response) == f"{shop_app.url_prefix}/"


def test_a_path_in_the_app_is_followed(shop_app):
    target = f"{shop_app.url_prefix}/admin/settings?tab=users"
    assert landing(shop_app, log_in(shop_app.client, target)) == target
    response = shop_app.client.get(f"/login?next={quote(target, safe='')}")
    assert landing(shop_app, response) == target


def test_a_path_outside_the_prefix_is_not_followed(shop_app):
    if not shop_app.url_prefix:
        pytest.skip("at the root, every path is the app's")
    # Another application behind the same proxy.
    assert landing(shop_app, log_in(shop_app.client, "/qbittorrent/")) == f"{PREFIX}/"
    assert landing(shop_app, log_in(shop_app.client, f"{PREFIX}x/")) == f"{PREFIX}/"
