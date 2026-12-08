"""Where the web server listens: OWNFOIL_HOST and OWNFOIL_PORT, and both entrypoints using them.

No server is started here: the entrypoints are stopped at the point they would bind.
"""
import pytest

import local
import utils
from constants import HTTP_HOST, HTTP_PORT
from utils import format_host_port, listen_address, listen_address_or_exit


class BindReached(Exception):
    """Raised by a fake server where the real one would bind, ending the entrypoint there."""


# label, OWNFOIL_HOST, OWNFOIL_PORT, expected (host, port)
VALID = [
    ("defaults", None, None, (HTTP_HOST, HTTP_PORT)),
    ("empty values are unset", "", "", (HTTP_HOST, HTTP_PORT)),
    ("blank values are unset", "  ", " ", (HTTP_HOST, HTTP_PORT)),
    ("IPv4 loopback", "127.0.0.1", "41816", ("127.0.0.1", 41816)),
    ("IPv4 with padding", " 127.0.0.1 ", " 41816 ", ("127.0.0.1", 41816)),
    ("IPv6 loopback", "::1", None, ("::1", HTTP_PORT)),
    ("IPv6 in brackets", "[::1]", "8080", ("::1", 8080)),
    ("IPv6 wildcard", "::", None, ("::", HTTP_PORT)),
    ("IPv6 with a zone", "fe80::1%eth0", None, ("fe80::1%eth0", HTTP_PORT)),
    ("hostname", "localhost", None, ("localhost", HTTP_PORT)),
    ("dotted hostname", "shop-01.example.internal", None, ("shop-01.example.internal", HTTP_PORT)),
    ("lowest port", None, "1", (HTTP_HOST, 1)),
    ("highest port", None, "65535", (HTTP_HOST, 65535)),
]

# label, OWNFOIL_HOST, OWNFOIL_PORT, variable named in the error
INVALID = [
    ("port zero", None, "0", "OWNFOIL_PORT"),
    ("port too high", None, "65536", "OWNFOIL_PORT"),
    ("negative port", None, "-1", "OWNFOIL_PORT"),
    ("port not a number", None, "http", "OWNFOIL_PORT"),
    ("fractional port", None, "8465.0", "OWNFOIL_PORT"),
    ("non-ASCII digits", None, "８４６５", "OWNFOIL_PORT"),
    ("host with a port", "127.0.0.1:41816", None, "OWNFOIL_HOST"),
    ("bad IPv6", "::1::2", None, "OWNFOIL_HOST"),
    ("host with a scheme", "http://localhost", None, "OWNFOIL_HOST"),
    ("host with a space", "my host", None, "OWNFOIL_HOST"),
]


def environ(host, port):
    env = {}
    if host is not None:
        env["OWNFOIL_HOST"] = host
    if port is not None:
        env["OWNFOIL_PORT"] = port
    return env


@pytest.mark.parametrize("host, port, expected",
                         [case[1:] for case in VALID], ids=[case[0] for case in VALID])
def test_valid_addresses(host, port, expected):
    assert listen_address(environ(host, port)) == expected


@pytest.mark.parametrize("host, port, variable",
                         [case[1:] for case in INVALID], ids=[case[0] for case in INVALID])
def test_invalid_addresses_name_the_variable(host, port, variable):
    with pytest.raises(ValueError, match=variable):
        listen_address(environ(host, port))


def test_defaults_keep_listening_everywhere_on_8465():
    """Existing installs set neither variable, and must keep serving where they always did."""
    assert listen_address({}) == ("0.0.0.0", 8465)


def test_reads_the_process_environment(monkeypatch):
    monkeypatch.setenv("OWNFOIL_HOST", "127.0.0.1")
    monkeypatch.setenv("OWNFOIL_PORT", "41816")

    assert listen_address() == ("127.0.0.1", 41816)


def test_an_unusable_value_exits_with_its_message():
    with pytest.raises(SystemExit) as exc:
        listen_address_or_exit({"OWNFOIL_PORT": "70000"})

    assert "OWNFOIL_PORT" in str(exc.value.code) and "70000" in str(exc.value.code)


@pytest.mark.parametrize("host, port, expected", [
    ("0.0.0.0", 8465, "0.0.0.0:8465"),
    ("127.0.0.1", 41816, "127.0.0.1:41816"),
    ("localhost", 80, "localhost:80"),
    ("::1", 41816, "[::1]:41816"),
    ("::", 8465, "[::]:8465"),
])
def test_format_host_port(host, port, expected):
    assert format_host_port(host, port) == expected


# --- run.py (Gunicorn, not installed on Windows) ---

@pytest.fixture
def run():
    pytest.importorskip("gunicorn")
    import run
    return run


@pytest.mark.parametrize("host, port, bind", [
    ("0.0.0.0", 8465, "0.0.0.0:8465"),
    ("127.0.0.1", 41816, "127.0.0.1:41816"),
    ("::1", 41816, "[::1]:41816"),
])
def test_gunicorn_binds_the_configured_address(run, host, port, bind):
    options = run.gunicorn_options(host, port)

    assert options["bind"] == bind
    # Gunicorn itself accepts it: loading the options is what run() would do before binding.
    assert run.OwnfoilServer(object(), options).cfg.bind == [bind]


def test_gunicorn_options_carry_the_hooks(run):
    def post_fork(server, worker):
        pass

    assert run.gunicorn_options("0.0.0.0", 8465, post_fork=post_fork)["post_fork"] is post_fork


@pytest.fixture
def no_init(monkeypatch):
    """Skip the database and user setup both entrypoints run before serving."""
    import auth
    import db
    import tasks
    monkeypatch.setattr(db, "init_db", lambda app: None)
    monkeypatch.setattr(auth, "init_users", lambda app: None)
    monkeypatch.setattr(tasks, "cleanup_tasks", lambda: None)


def test_run_serves_on_the_environment_address(run, no_init, monkeypatch):
    monkeypatch.setenv("OWNFOIL_HOST", "127.0.0.1")
    monkeypatch.setenv("OWNFOIL_PORT", "41816")
    served = []

    class FakeServer:
        def __init__(self, application, options):
            served.append(options)

        def run(self):
            raise BindReached

    monkeypatch.setattr(run, "OwnfoilServer", FakeServer)
    with pytest.raises(BindReached):
        run.main()

    assert served[0]["bind"] == "127.0.0.1:41816"


def test_run_refuses_a_bad_port_before_initializing(run, monkeypatch):
    import db
    monkeypatch.setenv("OWNFOIL_PORT", "0")
    monkeypatch.setattr(db, "init_db", lambda app: pytest.fail("initialized with a bad port"))

    with pytest.raises(SystemExit, match="OWNFOIL_PORT"):
        run.main()


# --- local.py (Werkzeug) ---

def test_local_serves_on_the_environment_address(no_init, monkeypatch):
    import app as app_mod
    import worker_pool
    monkeypatch.setenv("OWNFOIL_HOST", "::1")
    monkeypatch.setenv("OWNFOIL_PORT", "41816")
    monkeypatch.setattr(app_mod, "init", lambda: None)
    monkeypatch.setattr(app_mod, "watcher", None)

    class FakePool:
        def __init__(self, app, initial_count=1):
            pass

        def shutdown(self):
            pass

    monkeypatch.setattr(worker_pool, "WorkerPool", FakePool)
    monkeypatch.setattr(app_mod, "pool", None)
    bound = []

    def fake_make_server(host, port, app, threaded=False):
        bound.append((host, port))
        raise BindReached

    monkeypatch.setattr(local, "make_server", fake_make_server)
    with pytest.raises(BindReached):
        local.main()

    # Werkzeug takes the bare address, and picks IPv6 from the colon in it.
    assert bound == [("::1", 41816)]


def test_local_refuses_a_bad_host_before_initializing(monkeypatch):
    import db
    monkeypatch.setenv("OWNFOIL_HOST", "127.0.0.1:41816")
    monkeypatch.setattr(db, "init_db", lambda app: pytest.fail("initialized with a bad host"))

    with pytest.raises(SystemExit, match="OWNFOIL_HOST"):
        local.main()


@pytest.mark.parametrize("host, expected", [
    ("127.0.0.1", "http://127.0.0.1:41816"),
    ("::1", "http://[::1]:41816"),
    ("localhost", "http://localhost:41816"),
])
def test_ui_url_opens_a_specific_host_itself(monkeypatch, host, expected):
    """Bound to one address, that is the only one that answers: the LAN IP would not."""
    monkeypatch.setattr(utils, "get_lan_ip", lambda: "192.168.1.155")

    assert local._ui_url(host, 41816) == expected


def test_ui_url_on_the_ipv6_wildcard_prefers_the_lan_ip(monkeypatch):
    monkeypatch.setattr(utils, "get_lan_ip", lambda: "192.168.1.155")

    assert local._ui_url("::", 41816) == "http://192.168.1.155:41816"
