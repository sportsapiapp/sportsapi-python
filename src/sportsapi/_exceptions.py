"""Errors raised by the SDK: one class per HTTP status the API answers, plus transport errors.

Every error is a `SportsAPIError`. An API answer's ``{ "error": { "code", "message", "upgradeUrl" } }``
is read into `code`, `message` and `upgrade_url`; `retry_after` is the ``Retry-After`` header in seconds,
`rate_limit` the ``RateLimit-Limit`` / ``-Remaining`` / ``-Reset`` headers and `headers` all of them.
"""

from __future__ import annotations

import json
import time
from collections.abc import Mapping
from email.utils import parsedate_to_datetime
from typing import Any

from typing_extensions import TypedDict

__all__ = [
    "APIConnectionError",
    "APITimeoutError",
    "AuthenticationError",
    "BadRequestError",
    "NotFoundError",
    "PaymentRequiredError",
    "PermissionDeniedError",
    "RateLimitError",
    "RateLimitInfo",
    "ServerError",
    "SportsAPIError",
    "StreamError",
    "UnavailableError",
    "rate_limit_of",
    "status_error",
]


class RateLimitInfo(TypedDict):
    """The quota headers of an answer (``RateLimit-Limit`` / ``-Remaining`` / ``-Reset``)."""

    limit: int
    """Requests the quota period allows."""
    remaining: int
    """Requests left in the period."""
    reset: int
    """Seconds until the period resets."""


def rate_limit_of(headers: Mapping[str, str]) -> RateLimitInfo | None:
    """The quota an answer's headers report, or None when it has none."""
    raw = [headers.get(f"ratelimit-{k}") for k in ("limit", "remaining", "reset")]
    try:
        limit, remaining, reset = (int(str(v).strip()) for v in raw)
    except ValueError:
        return None
    return {"limit": limit, "remaining": remaining, "reset": reset}


class SportsAPIError(Exception):
    """Base class of every SDK error."""

    status: int | None
    code: str | None
    retry_after: float | None
    upgrade_url: str | None
    rate_limit: RateLimitInfo | None
    headers: Mapping[str, str]
    body: Any

    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        code: str | None = None,
        retry_after: float | None = None,
        upgrade_url: str | None = None,
        headers: Mapping[str, str] | None = None,
        rate_limit: RateLimitInfo | None = None,
        body: Any = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code
        self.retry_after = retry_after
        self.upgrade_url = upgrade_url
        self.headers = headers if headers is not None else {}
        self.rate_limit = rate_limit
        self.body = body

    def __str__(self) -> str:
        head = " ".join(str(x) for x in (self.status, self.code) if x is not None)
        return f"{head}: {self.message}" if head else self.message


class BadRequestError(SportsAPIError):
    """400: a parameter is missing or invalid (``bad_request``)."""


class AuthenticationError(SportsAPIError):
    """401: no API key, or an invalid one (``unauthorized``)."""


class PaymentRequiredError(SportsAPIError):
    """402: ``free_trial_ended`` — the account's Free trial ended; every route answers this until a plan
    is bought (`upgrade_url` links the plans). Never retried."""


class PermissionDeniedError(SportsAPIError):
    """403: ``endpoint_not_in_plan``, ``history_not_in_plan``, ``ip_not_allowed``, ``ws_not_available``,
    ``origin_not_allowed``, ``mcp_key``, ``account_suspended_multi_account``."""


class NotFoundError(SportsAPIError):
    """404: ``not_found`` (an id we never issued), ``no_data``, ``not_supported``."""


class RateLimitError(SportsAPIError):
    """429: ``rate_limited`` (per minute), ``quota_exceeded`` (the plan's quota), ``export_limit``."""


class UnavailableError(SportsAPIError):
    """503: data temporarily unavailable (``upstream_unavailable``); see `retry_after`."""


class ServerError(SportsAPIError):
    """Any other 5xx."""


class APIConnectionError(SportsAPIError):
    """The request never got an answer (DNS, refused, reset). Not named ``ConnectionError``: that
    would shadow Python's builtin of the same name."""


class APITimeoutError(APIConnectionError):
    """An attempt took longer than the client's timeout."""


class StreamError(SportsAPIError):
    """The WebSocket stream ended for good: the server closed it for a policy reason (key revoked,
    account inactive, plan changed — close code 1008), or it spoke another protocol version.
    `close_code` and `close_reason` say which, when the server closed it."""

    def __init__(
        self, message: str, *, close_code: int | None = None, close_reason: str | None = None
    ) -> None:
        super().__init__(message)
        self.close_code = close_code
        self.close_reason = close_reason


_BY_STATUS: dict[int, type[SportsAPIError]] = {
    400: BadRequestError,
    401: AuthenticationError,
    402: PaymentRequiredError,
    403: PermissionDeniedError,
    404: NotFoundError,
    429: RateLimitError,
    503: UnavailableError,
}


def _retry_after(headers: Mapping[str, str]) -> float | None:
    """``Retry-After`` in seconds: delay-seconds, or an HTTP date (seconds from now, at least 0)."""
    raw = headers.get("retry-after")
    if raw is None:
        return None
    try:
        value = float(raw.strip())
    except ValueError:
        try:
            when = parsedate_to_datetime(raw.strip())
        except (TypeError, ValueError, IndexError):
            return None
        if when.tzinfo is None:
            return None
        return max(0.0, when.timestamp() - time.time())
    return value if value >= 0 else None


def status_error(status: int, text: str, headers: Mapping[str, str]) -> SportsAPIError:
    """The error for an answer with this status, body and headers."""
    body: Any = text
    code: str | None = None
    upgrade_url: str | None = None
    message = text.strip()[:500] or f"HTTP {status}"
    try:
        body = json.loads(text)
    except ValueError:
        pass
    if isinstance(body, dict):
        err = body.get("error")
        if isinstance(err, dict):
            if isinstance(err.get("code"), str):
                code = err["code"]
            if isinstance(err.get("message"), str):
                message = err["message"]
            if isinstance(err.get("upgradeUrl"), str):
                upgrade_url = err["upgradeUrl"]
    cls = _BY_STATUS.get(status, ServerError if status >= 500 else SportsAPIError)
    return cls(
        message,
        status=status,
        code=code,
        retry_after=_retry_after(headers),
        upgrade_url=upgrade_url,
        headers=headers,
        rate_limit=rate_limit_of(headers),
        body=body,
    )
