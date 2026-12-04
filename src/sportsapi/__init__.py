"""SportsAPI for Python: live scores, fixtures, standings, statistics and a WebSocket stream.

    from sportsapi import SportsAPI

    client = SportsAPI()  # SPORTSAPI_API_KEY
    lineups = client.fixtures.lineups(123)["data"]

Docs: https://sportsapi.app/docs
"""

from . import types
from ._core import API_KEY_ENV, BASE_URL_ENV, DEFAULT_BASE_URL
from ._exceptions import (
    APIConnectionError,
    APITimeoutError,
    AuthenticationError,
    BadRequestError,
    NotFoundError,
    PaymentRequiredError,
    PermissionDeniedError,
    RateLimitError,
    RateLimitInfo,
    ServerError,
    SportsAPIError,
    StreamError,
    UnavailableError,
)
from ._generated.client import AsyncSportsAPI, SportsAPI
from ._merge import merge_odds, merge_patch, merge_tracking
from ._stream import PROTOCOL_VERSION, AsyncStream, Stream
from ._version import __version__

__all__ = [
    "API_KEY_ENV",
    "BASE_URL_ENV",
    "DEFAULT_BASE_URL",
    "PROTOCOL_VERSION",
    "APIConnectionError",
    "APITimeoutError",
    "AsyncSportsAPI",
    "AsyncStream",
    "AuthenticationError",
    "BadRequestError",
    "NotFoundError",
    "PaymentRequiredError",
    "PermissionDeniedError",
    "RateLimitError",
    "RateLimitInfo",
    "ServerError",
    "SportsAPI",
    "SportsAPIError",
    "Stream",
    "StreamError",
    "UnavailableError",
    "__version__",
    "merge_odds",
    "merge_patch",
    "merge_tracking",
    "types",
]
