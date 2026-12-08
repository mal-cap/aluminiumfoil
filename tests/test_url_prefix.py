"""Serving Ownfoil below a URL prefix, as a reverse proxy at https://host/ownfoil/ does.

The app is mounted with PrefixMiddleware (OWNFOIL_URL_PREFIX). Everything a browser is sent
to - links, redirects, static files, the API calls the pages make - has to stay below the
prefix, and everything a shop client is given has to resolve against the address the client
was configured with, which already ends in it. Most tests run twice: at the root, where
nothing may change, and below the prefix.
"""
import json
import re
import socket
import threading
from urllib.parse import parse_qs, urlsplit

import pytest
from flask.testing import FlaskClient
from werkzeug.serving import make_server

import fixture
from discovery import discovery_payload
from settings import set_shop_settings
from url_prefix import (PrefixMiddleware, address_with_prefix,
                        normalize_url_prefix, url_prefix_from_env)

PREFIX = "/ownfoil"


@pytest.fixture(params=["", PREFIX], ids=["root", "prefixed"])
def url_prefix(request):
    return request.param


def raw_client(shop):
    """A client that sends paths as given, like someone reaching the port directly."""
    return FlaskClient(shop.app, shop.app.response_class)


def login(client, user="admin"):
    response = client.post("/login", data={"user": user, "password": fixture.PASSWORDS[user]})
    assert response.status_code == 302, response.get_data(as_text=True)
    return response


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


# --- Pages --------------------------------------------------------------------------------

# Attributes holding a URL the browser will request or navigate to.
URL_ATTRIBUTE = re.compile(r'\b(?:href|src|action)="([^"]*)"')
SCRIPT = re.compile(r"<script\b[^>]*>(.*?)</script>", re.S)
# A root path spelled out in script, without the appUrl() that adds the prefix.
SCRIPT_ROOT_PATH = re.compile(r"(?<!appUrl\()[\"'`]/(?:api|admin|title|login|logout|setup|static|site)\b")


def assert_links_stay_below(prefix, html):
    for url in URL_ATTRIBUTE.findall(html):
        if url.startswith("/") and not url.startswith("//"):
            assert url == prefix or url.startswith(prefix + "/"), f"link outside {prefix or '/'}: {url}"
    # Only under a prefix can a hand-written root path be told apart from one url_for
    # rendered into the script (which then starts with the prefix).
    if prefix:
        scripts = "\n".join(SCRIPT.findall(html))
        assert not SCRIPT_ROOT_PATH.findall(scripts), SCRIPT_ROOT_PATH.findall(scripts)


@pytest.fixture
def languages(monkeypatch, tmp_path):
    """The settings page lists titledb's languages, which a test install has not downloaded."""
    import app as app_mod
    (tmp_path / "languages.json").write_text(json.dumps({"US": ["en"]}))
    monkeypatch.setattr(app_mod, "TITLEDB_DIR", str(tmp_path))


ADMIN_PAGES = ["/", "/setup", "/title/0100000000010000", "/admin/settings", "/admin/services",
               "/admin/files", "/admin/tasks", "/admin/stats", "/requests", "/admin/acquisition"]


@pytest.mark.parametrize("page", ADMIN_PAGES)
def test_pages_link_only_below_the_prefix(shop_app, languages, page):
    login(shop_app.client)
    response = shop_app.client.get(page)
    html = response.get_data(as_text=True)

    assert response.status_code == 200, html
    assert f'<meta name="base-path" content="{shop_app.url_prefix}">' in html
    assert_links_stay_below(shop_app.url_prefix, html)


def test_the_login_page_posts_below_the_prefix(shop_app):
    html = shop_app.client.get("/login").get_data(as_text=True)

    assert f'action="{shop_app.url_prefix}/login"' in html
    assert_links_stay_below(shop_app.url_prefix, html)


def test_the_web_manifest_points_at_prefixed_icons(shop_app):
    manifest = json.loads(shop_app.client.get("/site.webmanifest").get_data(as_text=True))

    assert all(icon["src"].startswith(shop_app.url_prefix + "/static/") for icon in manifest["icons"])


def test_static_files_are_served_below_the_prefix(shop_app):
    for path in ("/static/style.css", "/static/js/paths.js", "/static/js/realtime.js"):
        response = shop_app.client.get(path)
        assert response.status_code == 200, path
        response.close()


# --- Redirects and the session --------------------------------------------------------------

def test_an_anonymous_admin_visit_is_sent_to_the_prefixed_login(shop_app):
    response = shop_app.client.get("/admin/settings")
    location = urlsplit(response.location)

    assert response.status_code == 302
    assert location.path == f"{shop_app.url_prefix}/login"
    # The page to come back to, as the browser will have to ask for it.
    assert parse_qs(location.query)["next"] == [f"{shop_app.url_prefix}/admin/settings"]


def test_logging_in_and_out_lands_on_the_prefixed_library(shop_app):
    assert login(shop_app.client).location == f"{shop_app.url_prefix}/"
    assert shop_app.client.get("/logout").location == f"{shop_app.url_prefix}/"


def test_the_session_cookie_is_scoped_to_the_prefix(shop_app):
    """Other applications behind the same proxy share the host: the path keeps their cookies
    of the same name from colliding with it. It is not a security boundary - a page on the
    same origin can still read or use it - so it does not keep it from them."""
    cookie = login(shop_app.client).headers["Set-Cookie"]

    assert f"Path={shop_app.url_prefix or '/'}" in cookie


def test_server_side_redirects_stay_below_the_prefix(shop_app):
    login(shop_app.client)

    assert shop_app.client.get("/admin").location == f"{shop_app.url_prefix}/admin/settings"
    assert shop_app.client.get("/no/such/page").location == f"{shop_app.url_prefix}/"


# --- The realtime WebSocket, over a real server ---------------------------------------------

def test_the_realtime_socket_upgrades_below_the_prefix(shop_app):
    """flask-sock takes the socket over from the server, so this needs a real one."""
    server = make_server("127.0.0.1", 0, shop_app.app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with socket.create_connection(("127.0.0.1", server.server_port), timeout=5) as conn:
            conn.sendall((
                f"GET {shop_app.url_prefix}/api/ws?topics=tasks HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{server.server_port}\r\n"
                "Upgrade: websocket\r\nConnection: Upgrade\r\n"
                "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\nSec-WebSocket-Version: 13\r\n\r\n"
            ).encode())
            status_line = conn.recv(1024).split(b"\r\n", 1)[0]
        assert b" 101 " in status_line, status_line
    finally:
        server.shutdown()
        server.server_close()


# --- Shop clients ---------------------------------------------------------------------------

@pytest.mark.parametrize("address, prefix, expected", [
    ("shop.example.com", "/ownfoil", "shop.example.com/ownfoil"),
    ("shop.example.com:8443", "/ownfoil", "shop.example.com:8443/ownfoil"),
    ("shop.example.com/", "/ownfoil", "shop.example.com/ownfoil"),
    ("shop.example.com", "", "shop.example.com"),
    ("", "/ownfoil", ""),
    # Already a full address: whoever typed it knows where the shop lives.
    ("shop.example.com/elsewhere", "/ownfoil", "shop.example.com/elsewhere"),
    ("https://shop.example.com/ownfoil", "/ownfoil", "https://shop.example.com/ownfoil"),
])
def test_addresses_given_to_clients_carry_the_prefix(address, prefix, expected):
    assert address_with_prefix(address, prefix) == expected


@pytest.mark.parametrize("path", [PREFIX, PREFIX + "/"])
def test_the_handshake_answers_at_the_bare_prefix(shop_app, path):
    """Sphaira adds a slash to the address it was given, other clients may not."""
    if not shop_app.url_prefix:
        pytest.skip("only a prefix can be given without its slash")
    set_shop_settings({"public": True, "host": "shop.example.com"})
    response = raw_client(shop_app).open(path, method="OPTIONS")

    assert response.status_code == 200
    assert response.json["remote"] == "shop.example.com" + shop_app.url_prefix


def test_discovery_advertises_the_prefixed_remote_address(shop_app):
    set_shop_settings({"host": "shop.example.com"})

    assert discovery_payload()["remote"] == "shop.example.com" + shop_app.url_prefix


def test_discovery_gives_the_configured_port_and_the_prefixed_remote(shop_app, monkeypatch):
    """OWNFOIL_PORT moves the port the console connects to; the prefix still rides on `remote`."""
    monkeypatch.setenv("OWNFOIL_PORT", "41816")
    set_shop_settings({"host": "shop.example.com"})
    payload = discovery_payload()

    assert payload["port"] == 41816
    assert payload["remote"] == "shop.example.com" + shop_app.url_prefix


@pytest.mark.parametrize("host, expected", [
    ("127.0.0.1", "http://127.0.0.1:41816"),
    ("::1", "http://[::1]:41816"),
    ("0.0.0.0", "http://192.168.1.155:41816"),
])
def test_the_browser_opens_the_bound_address_below_the_prefix(url_prefix, monkeypatch, host, expected):
    import local
    import url_prefix as url_prefix_mod
    import utils
    monkeypatch.setattr(url_prefix_mod, "_mounted", url_prefix)
    monkeypatch.setattr(utils, "get_lan_ip", lambda: "192.168.1.155")

    assert local._ui_url(host, 41816) == expected + url_prefix


DOWNLOADS = "{ apps(owned: true) { items { appId downloadUrl } } }"


def test_download_urls_resolve_against_the_address_a_client_was_given(shop_app):
    """downloadUrl stays relative to the shop's root: Sphaira and CyberFoil join it onto their
    configured address, which already ends in the prefix. Prefixing it here would double it."""
    set_shop_settings({"public": True})
    items = shop_app.client.post("/api/graphql", json={"query": DOWNLOADS}).json["data"]["apps"]["items"]
    url = next(item["downloadUrl"] for item in items if item["downloadUrl"])

    assert url.startswith("/api/download/")
    # The test client puts the prefix back in front, as Sphaira's base_url + url[1:] does.
    response = shop_app.client.get(url)
    assert response.status_code == 200
    response.close()


def test_the_setup_page_gives_clients_the_prefixed_addresses(shop_app):
    set_shop_settings({"host": "shop.example.com"})
    login(shop_app.client)
    html = shop_app.client.get("/setup").get_data(as_text=True)

    assert f"<code>shop.example.com{shop_app.url_prefix}</code>" in html
    assert f"<code>https://shop.example.com{shop_app.url_prefix}</code>" in html
