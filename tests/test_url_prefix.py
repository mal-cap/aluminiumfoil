"""Serving Ownfoil below a URL prefix, as a reverse proxy at https://host/ownfoil/ does.

The app is mounted with PrefixMiddleware (OWNFOIL_URL_PREFIX). Everything a browser is sent
to - links, redirects, static files, the API calls the pages make - has to stay below the
prefix, and everything a shop client is given has to resolve against the address the client
was configured with, which already ends in it. Most tests run twice: at the root, where
nothing may change, and below the prefix.
"""
import pytest
from flask.testing import FlaskClient

from url_prefix import PrefixMiddleware, normalize_url_prefix, url_prefix_from_env

PREFIX = "/ownfoil"


@pytest.fixture(params=["", PREFIX], ids=["root", "prefixed"])
def url_prefix(request):
    return request.param


def raw_client(shop):
    """A client that sends paths as given, like someone reaching the port directly."""
    return FlaskClient(shop.app, shop.app.response_class)


# --- Configuration ---------------------------------------------------------------------

@pytest.mark.parametrize("value, prefix", [
    (None, ""),
    ("", ""),
    ("/", ""),
    ("  ", ""),
    ("ownfoil", "/ownfoil"),
    ("/ownfoil", "/ownfoil"),
    ("/ownfoil/", "/ownfoil"),
    (" /apps/ownfoil// ", "/apps/ownfoil"),
    ("/own-foil_2.0~x", "/own-foil_2.0~x"),
])
def test_the_prefix_is_normalised(value, prefix):
    assert normalize_url_prefix(value) == prefix


@pytest.mark.parametrize("value", [
    "/own foil", "/ownfoil?x=1", "/ownfoil#top", "/a//b", "/a/../b", "/./a", "/%2e%2e",
    "https://example.com/ownfoil", "/ownföil",
])
def test_an_unusable_prefix_is_refused(value):
    with pytest.raises(ValueError):
        normalize_url_prefix(value)


def test_the_ownfoil_variable_wins_over_the_generic_one():
    assert url_prefix_from_env({}) == ""
    assert url_prefix_from_env({"URL_PREFIX": "/generic"}) == "/generic"
    assert url_prefix_from_env({"OWNFOIL_URL_PREFIX": "/ownfoil/", "URL_PREFIX": "/generic"}) == "/ownfoil"
    # Set but empty is an explicit "no prefix", not a fall through to the generic name.
    assert url_prefix_from_env({"OWNFOIL_URL_PREFIX": "", "URL_PREFIX": "/generic"}) == ""


# --- The middleware on its own -----------------------------------------------------------

def mounted(prefix):
    """PrefixMiddleware over an app that reports where it thinks it is."""
    def app(environ, start_response):
        start_response("200 OK", [("Content-Type", "text/plain")])
        return [f"{environ['SCRIPT_NAME']}|{environ['PATH_INFO']}".encode()]
    return PrefixMiddleware(app, prefix)


def call(wsgi, path, script_name=""):
    status = []
    body = b"".join(wsgi({"PATH_INFO": path, "SCRIPT_NAME": script_name, "REQUEST_METHOD": "GET",
                          "SERVER_NAME": "localhost", "SERVER_PORT": "80", "wsgi.url_scheme": "http"},
                         lambda s, h, e=None: status.append(s)))
    return status[0], body.decode()


@pytest.mark.parametrize("path, seen", [
    ("/ownfoil", "/ownfoil|/"),
    ("/ownfoil/", "/ownfoil|/"),
    ("/ownfoil/api/graphql", "/ownfoil|/api/graphql"),
    ("/ownfoil/ownfoil", "/ownfoil|/ownfoil"),
])
def test_the_prefix_moves_from_the_path_to_the_script_name(path, seen):
    assert call(mounted(PREFIX), path) == ("200 OK", seen)


@pytest.mark.parametrize("path", ["/", "/api/graphql", "/ownfoilx", "/ownfoilx/api", "/Ownfoil/", ""])
def test_paths_outside_the_prefix_are_not_found(path):
    status, body = call(mounted(PREFIX), path)

    assert status.startswith("404")
    assert "/ownfoil/" in body  # says where the server is, for whoever is debugging a proxy


def test_without_a_prefix_every_request_passes_through_untouched():
    assert call(mounted(""), "/api/graphql") == ("200 OK", "|/api/graphql")


def test_a_script_name_the_server_already_set_is_kept():
    assert call(mounted(PREFIX), "/ownfoil/x", script_name="/outer") == ("200 OK", "/outer/ownfoil|/x")


# --- Outside the prefix ---------------------------------------------------------------------

@pytest.mark.parametrize("method, path", [
    ("GET", "/"), ("OPTIONS", "/"), ("POST", "/api/graphql"), ("GET", "/static/style.css"),
    ("GET", "/login"),
])
def test_nothing_is_served_outside_the_prefix(shop_app, method, path):
    if not shop_app.url_prefix:
        pytest.skip("at the root every path is inside")
    response = raw_client(shop_app).open(path, method=method)

    assert response.status_code == 404
    assert f"{shop_app.url_prefix}/" in response.get_data(as_text=True)
