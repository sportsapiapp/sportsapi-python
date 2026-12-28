"""Tests stay on this machine: every connection and name lookup that is not loopback is refused and kept.

``conftest.py`` installs it and fails the test that made a try, even when the code under test swallowed
the error. ``TESTS_MAY_REACH_HOSTS`` (comma-separated) is the exception for the opt-in live test, set by
hand; no script sets it.
"""

from __future__ import annotations

import ipaddress
import os
import socket
from typing import Any

ALLOW_ENV = "TESTS_MAY_REACH_HOSTS"
tries: list[str] = []
_allowed_ips: set[str] = set()


class NetworkRefusedError(OSError):
    pass


def _is_loopback(host: str) -> bool:
    if host in ("localhost", ""):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _allowed(host: str) -> bool:
    return host.lower() in {h.strip().lower() for h in os.environ.get(ALLOW_ENV, "").split(",") if h.strip()}


def _refuse(target: str) -> NetworkRefusedError:
    tries.append(target)
    return NetworkRefusedError(f"a test tried to leave the machine: {target}")


def _check(address: Any) -> None:
    # The machine's services (D-Bus, Docker, an ssh agent) listen on sockets there.
    if isinstance(address, (str, bytes)) and os.fsdecode(address).startswith(("/run/", "/var/run/")):
        raise _refuse(f"unix {os.fsdecode(address)}")
    if isinstance(address, tuple):
        host = str(address[0])
        if not (_is_loopback(host) or _allowed(host) or host in _allowed_ips):
            raise _refuse(f"{host}:{address[1]}")


def install() -> None:
    real_connect, real_connect_ex = socket.socket.connect, socket.socket.connect_ex
    real_lookup = socket.getaddrinfo

    def connect(self: socket.socket, address: Any) -> None:
        _check(address)
        real_connect(self, address)

    def connect_ex(self: socket.socket, address: Any) -> int:
        _check(address)
        return real_connect_ex(self, address)

    def getaddrinfo(host: Any, *args: Any, **kwargs: Any) -> Any:
        name = host.decode() if isinstance(host, bytes) else host or ""
        if _allowed(name):
            found = real_lookup(host, *args, **kwargs)
            _allowed_ips.update(str(f[4][0]) for f in found)
            return found
        if not _is_loopback(name):
            raise _refuse(f"dns {name}")
        return real_lookup(host, *args, **kwargs)

    for name, guarded in (("connect", connect), ("connect_ex", connect_ex)):
        setattr(socket.socket, name, guarded)
    setattr(socket, "getaddrinfo", getaddrinfo)  # noqa: B010 (mypy: a function is not assignable)
