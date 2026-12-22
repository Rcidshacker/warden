"""In-process egress allowlist for the worker (docs/02, prompt injection control 4).

After install(), Python code in this process cannot look up or connect to a host that is not listed: it gets
EgressDenied. The check is by host, not by port. An IP address is accepted if it is listed, or if socket.getaddrinfo
returned it for a listed name. Loopback is not special. An HTTP proxy is a host like any other and must be listed.
httpx reports the refusal as httpx.ConnectError, with the same message and EgressDenied in its cause chain.

This is a guard against a buggy or tricked tool, not a sandbox. It does NOT cover: native code that opens its own
sockets (libpq, c-ares, libuv loops such as uvloop, LiteLLM's Rust extension), subprocesses, or malicious in-process
code, which can undo it. Those need a network-level egress rule where the worker is deployed. psycopg does resolve
database host names through socket.getaddrinfo, so every database host the worker uses must be listed.

Two things about the pinned LiteLLM, for whoever calls install():
- Its Rust extension fetches the model cost map from GitHub at import, unseen by this guard. Set
  LITELLM_LOCAL_MODEL_COST_MAP=true before importing litellm.
- Its Windows wheel ships one tokenizer file with CRLF line endings, so tiktoken downloads it again on first use, and
  model calls then fail under the guard. Point CUSTOM_TIKTOKEN_CACHE_DIR at a corrected copy, or read
  litellm.encoding once before install().

The audit hook sees lookups and ordinary connects and cannot be removed. The Windows proactor event loop connects
without raising an audit event, so its two send paths are wrapped as well.
"""
import ipaddress
import logging
import re
import socket
import sys
import threading
from collections.abc import Iterable, Mapping
from urllib.parse import urlsplit

import psycopg
from psycopg.conninfo import conninfo_to_dict

log = logging.getLogger(__name__)

# The defaults in the pinned LiteLLM for anthropic/, gemini/ and nvidia_nim/, plus the GitHub API.
API_HOSTS = ("api.anthropic.com", "generativelanguage.googleapis.com", "integrate.api.nvidia.com", "api.github.com")

_allowed: frozenset[str] | None = None  # None: no policy, everything passes
_resolved: set[str] = set()             # addresses that listed names resolved to
_patched = False
_local = threading.local()


class EgressDenied(PermissionError):
    """An outbound lookup or connection to a host that is not on the allowlist."""


def default_hosts(environ: Mapping[str, str]) -> set[str]:
    """The hosts the worker needs: model APIs, GitHub, the worker database, and Ollama when configured."""
    hosts = set(API_HOSTS)
    for name in ("OLLAMA_BASE_URL", "OLLAMA_API_BASE"):  # LiteLLM itself reads only OLLAMA_API_BASE
        if url := environ.get(name):
            hosts.add(urlsplit(url if "//" in url else f"//{url}").hostname or "")
    if url := environ.get("WARDEN_WORKER_DATABASE_URL"):
        try:
            info = conninfo_to_dict(re.sub(r"^(postgres(?:ql)?)\+\w+://", r"\1://", url))  # SQLAlchemy's +driver
        except psycopg.Error:
            raise ValueError("WARDEN_WORKER_DATABASE_URL is not a readable connection string") from None  # may echo the password
        for key in ("host", "hostaddr"):
            hosts.update(str(info.get(key) or "").split(","))
    return hosts - {""}


def install(allowed_hosts: Iterable[str]) -> None:
    """Allow outbound traffic to these hosts only, for the rest of the process. A second call replaces the list."""
    global _allowed, _patched
    _resolved.clear()
    _allowed = frozenset(map(_norm, allowed_hosts))
    if not _patched:
        _patched = True
        _patch()


def _norm(host: str | bytes) -> str:
    text = (host.decode("ascii", "replace") if isinstance(host, bytes) else host).rstrip(".").lower()
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        return text
    return str(getattr(ip, "ipv4_mapped", None) or ip)


def _is_ip(host: str | bytes) -> bool:
    try:
        ipaddress.ip_address(_norm(host))
    except ValueError:
        return False
    return True


def _check(host: str | bytes) -> None:
    name = _norm(host)
    if _allowed is None or name in _allowed or name in _resolved:
        return
    log.warning("egress denied: %s", name)
    raise EgressDenied(f"egress to {name} denied: host is not on the allowlist")


def _check_address(sock, address) -> None:
    if address is not None and sock.family in (socket.AF_INET, socket.AF_INET6) and not getattr(_local, "pair", False):
        _check(address[0])


def _hook(event: str, args: tuple) -> None:
    if _allowed is None or not event.startswith("socket."):
        return
    if event in ("socket.connect", "socket.sendto", "socket.sendmsg"):
        _check_address(*args)
    elif event == "socket.getnameinfo":  # a reverse lookup is a query about the address in args[0]
        _check(args[0][0])
    elif event == "socket.gethostbyaddr":  # looks a name up forwards, and an address backwards
        _check(args[0])
    elif event in ("socket.getaddrinfo", "socket.gethostbyname"):
        host = args[0]
        if host and not _is_ip(host):  # a numeric address sends no query; connecting to it is checked above
            _check(host)


def _patch() -> None:
    sys.addaudithook(_hook)
    getaddrinfo, socketpair = socket.getaddrinfo, socket.socketpair

    def recording_getaddrinfo(host, *args, **kwargs):
        result = getaddrinfo(host, *args, **kwargs)
        if _allowed is not None and host and _norm(host) in _allowed:
            _resolved.update(_norm(entry[4][0]) for entry in result)
        return result

    def local_socketpair(*args, **kwargs):  # on Windows it connects over loopback, and every event loop needs one
        _local.pair = True
        try:
            return socketpair(*args, **kwargs)
        finally:
            _local.pair = False

    socket.getaddrinfo, socket.socketpair = recording_getaddrinfo, local_socketpair

    if sys.platform == "win32":
        from asyncio.windows_events import IocpProactor

        connect, sendto = IocpProactor.connect, IocpProactor.sendto

        def checked_connect(self, conn, address):
            _check_address(conn, address)
            return connect(self, conn, address)

        def checked_sendto(self, conn, buf, flags=0, addr=None):
            _check_address(conn, addr)
            return sendto(self, conn, buf, flags, addr)

        IocpProactor.connect, IocpProactor.sendto = checked_connect, checked_sendto
