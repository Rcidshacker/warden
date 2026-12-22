"""Egress allowlist (docs/02). No test reaches the internet: the allowed path is a listener on 127.0.0.1, and the
denied hosts are a reserved name (.example) or a TEST-NET address.
"""
import asyncio
import logging
import socket
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest

from warden import egress
from warden.egress import API_HOSTS, EgressDenied, default_hosts, install

TEST_NET = "203.0.113.7"


class Ok(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def port():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Ok)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_address[1]
    server.shutdown()
    server.server_close()


@pytest.fixture(autouse=True)
def scoped(monkeypatch):
    monkeypatch.setattr(egress, "_allowed", None)  # restored after each test, which switches the policy off again


def connect(host, port):
    socket.create_connection((host, port), timeout=1).close()


def test_listed_address_connects_and_loopback_needs_listing(port):
    install(["127.0.0.1"])
    connect("127.0.0.1", port)
    install([])
    with pytest.raises(EgressDenied):
        connect("127.0.0.1", port)


def test_listed_name_works_by_the_address_it_resolved_to(port):
    install(["LocalHost."])
    with pytest.raises(EgressDenied):
        socket.socket().connect(("127.0.0.1", port))  # not listed and not yet resolved from a listed name
    connect("localhost", port)
    with socket.socket() as s:
        s.connect(("127.0.0.1", port))


def test_denied_name_is_refused_at_lookup_and_only_the_host_is_logged(caplog):
    install(["127.0.0.1"])
    with caplog.at_level(logging.WARNING, "warden.egress"):
        with pytest.raises(EgressDenied, match="evil.example"):
            connect("evil.example", 443)
        with pytest.raises(EgressDenied):
            socket.gethostbyname("evil.example")
    assert caplog.messages[0] == "egress denied: evil.example"


@pytest.mark.parametrize("call", ["connect", "connect_ex", "sendto"])
def test_denied_raw_ip_is_refused(call):
    install(["127.0.0.1"])
    kind = socket.SOCK_DGRAM if call == "sendto" else socket.SOCK_STREAM
    with socket.socket(socket.AF_INET, kind) as s:
        s.settimeout(1)
        with pytest.raises(EgressDenied):
            s.sendto(b"x", (TEST_NET, 9)) if call == "sendto" else getattr(s, call)((TEST_NET, 9))


LOOPS = [asyncio.SelectorEventLoop] + ([asyncio.ProactorEventLoop] if sys.platform == "win32" else [])


@pytest.mark.parametrize("loop", LOOPS)
def test_asyncio_allows_listed_and_denies_name_and_raw_ip(port, loop):
    install(["127.0.0.1"])  # the loop's own socketpair still has to work

    async def go():
        _, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.close()
        for host in ("evil.example", TEST_NET):
            with pytest.raises(EgressDenied):
                await asyncio.wait_for(asyncio.open_connection(host, 9), 1)

    asyncio.run(go(), loop_factory=loop)


def test_loop_can_start_when_loopback_is_not_listed():
    install([])
    asyncio.run(asyncio.sleep(0))


def denied_in_chain(exc):
    while exc and not isinstance(exc, EgressDenied):
        exc = exc.__cause__ or exc.__context__
    return exc is not None


def test_httpx_sync_and_async(port):
    install(["localhost"])
    assert httpx.get(f"http://localhost:{port}/", trust_env=False).status_code == 200

    async def go(url):
        async with httpx.AsyncClient(trust_env=False, timeout=1) as client:
            return await client.get(url)

    assert asyncio.run(go(f"http://localhost:{port}/")).status_code == 200
    for url in ("http://evil.example/", f"http://{TEST_NET}/"):
        for call in (lambda u=url: httpx.get(u, trust_env=False, timeout=1), lambda u=url: asyncio.run(go(u))):
            with pytest.raises(httpx.ConnectError) as info:
                call()
            assert denied_in_chain(info.value)


def test_default_hosts():
    assert default_hosts({}) == set(API_HOSTS)
    hosts = default_hosts({
        "OLLAMA_BASE_URL": "http://localhost:11434",
        "WARDEN_WORKER_DATABASE_URL": "postgresql://warden_worker@db.abc.supabase.co:5432/postgres",
    })
    assert hosts == set(API_HOSTS) | {"localhost", "db.abc.supabase.co"}
    assert "10.0.0.5" in default_hosts({"WARDEN_WORKER_DATABASE_URL": "host=10.0.0.5 dbname=postgres"})


def test_reverse_lookups_are_refused():
    egress.install([])
    with pytest.raises(egress.EgressDenied):
        socket.gethostbyaddr("leak-probe.invalid")
    with pytest.raises(egress.EgressDenied):
        socket.getnameinfo(("192.0.2.1", 80), 0)


def test_unreadable_worker_url_does_not_leak_the_password():
    assert "db.example.com" in egress.default_hosts({"WARDEN_WORKER_DATABASE_URL": "postgresql+psycopg://u:hidden@db.example.com/x"})
    with pytest.raises(ValueError) as caught:
        egress.default_hosts({"WARDEN_WORKER_DATABASE_URL": "nonsense://u:hidden@h/x"})
    assert "hidden" not in str(caught.value)
