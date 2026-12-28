"""The kernel's part of "tests stay on this machine": where bubblewrap is installed, the whole run starts
again inside it, with no network but its own loopback, an empty ``/run`` (the machine's services listen there)
and its own process list. So what a test starts (a shell, git, curl) cannot get out either; ``network.py``
speaks for Python alone.
"""

from __future__ import annotations

import os
import socket
import stat
import sys
from pathlib import Path

from .network import ALLOW_ENV

BWRAP = Path("/usr/bin/bwrap")
INSIDE_ENV = "TESTS_INSIDE_WALL"
SOCKET_ENV = (
    "DBUS_SESSION_BUS_ADDRESS",
    "DBUS_SYSTEM_BUS_ADDRESS",
    "SSH_AUTH_SOCK",
    "XDG_RUNTIME_DIR",
    "DOCKER_HOST",
)


def _host_sockets() -> list[str]:
    """The socket files of this machine outside /run (another server's, an agent's in /tmp)."""
    found: list[str] = []
    for line in Path("/proc/net/unix").read_text().splitlines():
        _, slash, rest = line.partition(" /")
        file = f"/{rest}"
        if not slash or file.startswith(("/run/", "/var/run/")) or file in found:
            continue
        try:
            is_socket = stat.S_ISSOCK(os.stat(file).st_mode)
        except OSError:  # gone, or in a folder this user may not enter
            continue
        if is_socket:
            found.append(file)
    return found


def stands() -> bool:
    """Read from the kernel, not from a flag."""
    names = [name for _, name in socket.if_nameindex()]
    return names == ["lo"] and Path("/proc/1/comm").read_text().strip() == BWRAP.name


def command() -> list[str] | None:
    """What starts this run again behind the wall.

    None: it is inside, there is no bubblewrap, or a host is allowed by hand.
    """
    if os.environ.get(INSIDE_ENV):
        if not stands():
            raise RuntimeError("the network wall of the tests did not hold: no test runs")
        return None
    if os.environ.get(ALLOW_ENV) or not BWRAP.exists():
        return None
    covered = [arg for file in _host_sockets() for arg in ("--ro-bind", "/dev/null", file)]
    wall = ["--unshare-net", "--unshare-pid", "--die-with-parent", "--dev-bind", "/", "/"]
    wall += ["--proc", "/proc", "--tmpfs", "/run"]
    return [str(BWRAP), *wall, *covered, "--", sys.executable, *sys.orig_argv[1:]]


def environment() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if k not in SOCKET_ENV} | {INSIDE_ENV: "1"}
