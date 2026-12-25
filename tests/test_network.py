from __future__ import annotations

import socket

import httpx
import pytest

from sportsapi import APIConnectionError, SportsAPI

from . import network


def _taken() -> list[str]:
    taken = list(network.tries)
    network.tries.clear()
    return taken


def test_another_machine_is_refused_and_kept() -> None:
    with socket.socket() as s, pytest.raises(network.NetworkRefusedError):
        s.connect(("192.0.2.1", 443))
    with pytest.raises(httpx.ConnectError):
        httpx.get("http://api.test.invalid/")
    assert _taken() == ["192.0.2.1:443", "dns api.test.invalid"]


def test_a_client_that_forgot_its_mock_is_refused() -> None:
    with (
        SportsAPI(api_key="sk_test_key", base_url="http://api.test.invalid", max_retries=0) as c,
        pytest.raises(APIConnectionError),
    ):
        c.sports.list()
    assert _taken() == ["dns api.test.invalid"]


def test_loopback_goes_through() -> None:
    with socket.create_server(("127.0.0.1", 0)) as server, socket.create_connection(server.getsockname()[:2]):
        assert _taken() == []
