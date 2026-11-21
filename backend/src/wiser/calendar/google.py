"""The Google Calendar adapter (ADR 0015).

The only module in the system that knows what a Google OAuth or free and busy
response looks like. Everything it returns is a ``BusyBlock`` or a refresh
token string, so no Google type crosses the port (slot-picker M11).

Hand-rolled on httpx, no Google libraries, following the idiom of every other
vendor adapter: an injectable client, an ``_owns_client`` flag, one private
``_post`` that maps status codes to the taxonomy once, and fixtures replayed
through ``httpx.MockTransport`` for the contract tests. Three small HTTP
requests did not justify three Google dependencies (ADR 0015, client A).

Three vendor facts shape this file:

* ``calendar.freebusy`` is the narrowest scope that authorises
  ``freebusy.query``, and it cannot read event content (ADR 0015 decision 2).
  The only calendar call made here is ``freebusy.query``, so no event title,
  attendee or description is ever requested (M8, SP-AC-12).
* Google returns a refresh token only when the authorisation request carries
  ``access_type=offline``, and reliably only with ``prompt=consent``, so the
  connection asks for both.
* Desktop clients use a loopback redirect on ``127.0.0.1`` with PKCE (ADR
  0015 decision 3). The out-of-band copy and paste flow no longer exists.

Tokens and authorisation codes are secrets (M9, SP-AC-10). They travel only
in request bodies, never in a URL (httpx logs request URLs), and no log line
or exception message here ever carries one. Error messages name the endpoint,
the status and Google's short error code, never ``error_description`` or a
response body.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import re
import secrets
import webbrowser
from collections.abc import Callable
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx

from wiser.calendar.base import (
    FREEBUSY_SCOPE,
    BusyBlock,
    CalendarAuthError,
    CalendarError,
    CalendarTimeoutError,
)

if TYPE_CHECKING:
    from wiser.config import Settings

# Google's error codes are short words: invalid_grant from OAuth, notFound or
# rateLimitExceeded from the Calendar API. Only a value of that shape, with no
# digit, dot or slash a token would carry, is echoed into an exception message.
_ERROR_CODE = re.compile(r"^[A-Za-z_]{1,64}$")
_LOOPBACK_HOST = "127.0.0.1"
# A request line and headers from a browser fit easily. A preconnect socket
# that never sends anything is dropped after this, so teardown cannot hang.
_LOOPBACK_READ_SECONDS = 10.0


class GoogleCalendarAdapter:
    name = "google"

    def __init__(self, settings: Settings, *, client: httpx.AsyncClient | None = None) -> None:
        if not settings.google_client_id or not settings.google_client_secret:
            raise ValueError("a Google OAuth client ID and secret are required")
        self._settings = settings
        self._oauth_base = settings.google_oauth_base_url.rstrip("/")
        self._calendar_base = settings.google_calendar_base_url.rstrip("/")
        # ADR 0006 parameter 31. The same bound covers each request and the
        # whole busy() call, so a slow refresh plus a slow query cannot add up
        # to twice the budget (SP-AC-4).
        self._timeout = settings.calendar_timeout_seconds
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=self._timeout)

    # ---------------------------------------------------------------- api

    async def busy(self, *, refresh_token: str, start: datetime, end: datetime) -> list[BusyBlock]:
        if start.tzinfo is None or end.tzinfo is None:
            raise ValueError("busy() needs timezone aware instants")
        try:
            async with asyncio.timeout(self._timeout):
                access_token = await self._refresh(refresh_token)
                body = await _post(
                    self._client,
                    f"{self._calendar_base}/freeBusy",
                    endpoint="freeBusy",
                    timeout=self._timeout,
                    json={
                        "timeMin": _rfc3339(start),
                        "timeMax": _rfc3339(end),
                        "items": [{"id": "primary"}],
                    },
                    headers={"Authorization": f"Bearer {access_token}"},
                )
        except TimeoutError as exc:
            raise CalendarTimeoutError(
                f"the calendar did not answer within {self._timeout}s"
            ) from exc
        return _as_busy_blocks(body)

    async def revoke(self, *, refresh_token: str) -> None:
        """SP-AC-13. Revoking the refresh token also revokes every access
        token issued from it. An already revoked token answers 400
        invalid_token, which is raised like any other failure, as the port
        says; the caller decides whether that still counts as disconnected."""
        await _post(
            self._client,
            f"{self._oauth_base}/revoke",
            endpoint="revoke",
            timeout=self._timeout,
            data={"token": refresh_token},
        )

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    # ------------------------------------------------------------ plumbing

    async def _refresh(self, refresh_token: str) -> str:
        """A short-lived access token for the one query that needs it. It is
        not cached, for the reason base.py gives for passing the refresh token
        per call: no long-lived object holds a usable credential."""
        body = await _post(
            self._client,
            f"{self._oauth_base}/token",
            endpoint="token",
            timeout=self._timeout,
            data={
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "client_id": self._settings.google_client_id,
                "client_secret": self._settings.google_client_secret,
            },
        )
        access_token = body.get("access_token")
        if not isinstance(access_token, str) or not access_token:
            raise CalendarError("token returned no access token")
        return access_token


# ------------------------------------------------------- loopback OAuth flow


def new_pkce_pair() -> tuple[str, str]:
    """A PKCE verifier and its S256 challenge (RFC 7636).

    ``token_urlsafe(64)`` gives 86 characters from the unreserved set, inside
    the 43 to 128 the RFC allows.
    """
    verifier = secrets.token_urlsafe(64)
    return verifier, _s256(verifier)


def build_authorization_url(
    settings: Settings, *, redirect_uri: str, challenge: str, state: str
) -> str:
    """The consent page URL (SP-AC-11).

    The scope is exactly ``calendar.freebusy`` and nothing else, because a
    broader scope would still work and so would never fail a functional test.
    ``include_granted_scopes`` is deliberately absent, so a token never picks
    up a scope granted to this client at some earlier time.
    """
    params = {
        "client_id": settings.google_client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": FREEBUSY_SCOPE,
        "access_type": "offline",
        "prompt": "consent",
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": state,
    }
    return f"{settings.google_auth_url}?{urlencode(params)}"


async def exchange_code(
    settings: Settings,
    *,
    code: str,
    verifier: str,
    redirect_uri: str,
    client: httpx.AsyncClient | None = None,
) -> str:
    """Trade the authorisation code for a refresh token.

    Granular consent lets the learner untick the calendar permission and
    still finish the flow. A token without the scope would only fail later,
    on the first pick, so that case is refused here when Google reports the
    granted scopes.
    """
    owns_client = client is None
    http = client or httpx.AsyncClient(timeout=settings.calendar_timeout_seconds)
    try:
        body = await _post(
            http,
            f"{settings.google_oauth_base_url.rstrip('/')}/token",
            endpoint="token",
            timeout=settings.calendar_timeout_seconds,
            data={
                "grant_type": "authorization_code",
                "code": code,
                "code_verifier": verifier,
                "redirect_uri": redirect_uri,
                "client_id": settings.google_client_id,
                "client_secret": settings.google_client_secret,
            },
        )
    finally:
        if owns_client:
            await http.aclose()
    granted = body.get("scope")
    if isinstance(granted, str) and FREEBUSY_SCOPE not in granted.split():
        raise CalendarAuthError(
            "the calendar permission was not granted; run wiser connect-calendar again "
            "and leave the free and busy box ticked"
        )
    refresh_token = body.get("refresh_token")
    if not isinstance(refresh_token, str) or not refresh_token:
        raise CalendarAuthError(
            "Google returned no refresh token; remove Wiser's access in your Google "
            "account settings and run wiser connect-calendar again"
        )
    return refresh_token


async def run_loopback_flow(
    settings: Settings,
    *,
    open_browser: Callable[[str], Any] = webbrowser.open,
    timeout_seconds: float = 300,
    client: httpx.AsyncClient | None = None,
) -> str:
    """ADR 0015 decision 3: the one-time ``wiser connect-calendar`` flow.

    Listens on ``127.0.0.1`` on a port the OS picks, opens the consent page,
    waits for Google's single redirect, checks ``state``, and exchanges the
    code. Returns the refresh token for the caller to encrypt and store.

    ``open_browser`` is called once the listener is up, with the consent URL.
    A caller that wants the URL printed as well wraps it. ``client`` exists so
    the contract tests can replay the token exchange offline.
    """
    if not settings.google_client_id or not settings.google_client_secret:
        raise ValueError("a Google OAuth client ID and secret are required")
    verifier, challenge = new_pkce_pair()
    state = secrets.token_urlsafe(32)
    outcome: asyncio.Future[str] = asyncio.get_running_loop().create_future()

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            await _serve_one(reader, writer, state=state, outcome=outcome)
        finally:
            writer.close()
            # A peer that has already gone is not this flow's problem.
            try:
                await writer.wait_closed()
            except (ConnectionError, OSError):
                pass

    server = await asyncio.start_server(handle, _LOOPBACK_HOST, 0)
    try:
        port = server.sockets[0].getsockname()[1]
        redirect_uri = f"http://{_LOOPBACK_HOST}:{port}"
        open_browser(
            build_authorization_url(
                settings, redirect_uri=redirect_uri, challenge=challenge, state=state
            )
        )
        try:
            code = await asyncio.wait_for(outcome, timeout=timeout_seconds)
        except TimeoutError as exc:
            raise CalendarAuthError(
                f"no answer from the Google consent page within {timeout_seconds:g} seconds; "
                "run wiser connect-calendar again"
            ) from exc
    finally:
        server.close()
        # A browser's idle preconnect sockets would otherwise hold
        # wait_closed() for the full read timeout after the learner clicks
        # Allow. The redirect's own connection is already closed by now.
        server.close_clients()
        await server.wait_closed()
    return await exchange_code(
        settings, code=code, verifier=verifier, redirect_uri=redirect_uri, client=client
    )


async def _serve_one(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    *,
    state: str,
    outcome: asyncio.Future[str],
) -> None:
    """Answer one loopback request and, if it is Google's redirect, settle
    the outcome. Anything without ``code`` or ``error``, such as the
    browser's favicon request, gets a 404 and leaves the flow waiting."""
    try:
        request_line = await asyncio.wait_for(reader.readline(), _LOOPBACK_READ_SECONDS)
        while True:
            header = await asyncio.wait_for(reader.readline(), _LOOPBACK_READ_SECONDS)
            if header in (b"\r\n", b"\n", b""):
                break
    except (TimeoutError, ConnectionError, OSError):
        return
    parts = request_line.decode("latin-1").split()
    if len(parts) < 2 or parts[0] != "GET":
        await _respond(writer, 405, "Method not allowed.")
        return
    params = parse_qs(urlsplit(parts[1]).query)
    code = params.get("code", [""])[0]
    error = params.get("error", [""])[0]
    returned_state = params.get("state", [""])[0]
    if not code and not error:
        await _respond(writer, 404, "Not found.")
        return
    if outcome.done():
        await _respond(
            writer, 409, "Wiser has already handled this sign-in. You can close this tab."
        )
        return

    failure: CalendarAuthError | None = None
    if not secrets.compare_digest(returned_state, state):
        # A stale tab or a forged request. Either way the code is not trusted.
        failure = CalendarAuthError(
            "the sign-in answer did not match this request; run wiser connect-calendar again"
        )
    elif error == "access_denied":
        failure = CalendarAuthError(
            "the Google consent screen was closed without granting access; "
            "run wiser connect-calendar again to connect the calendar"
        )
    elif error:
        failure = CalendarAuthError(f"Google refused the sign-in ({_safe_code(error)})")

    if failure is None:
        await _respond(writer, 200, "Wiser is connected to your calendar. You can close this tab.")
        outcome.set_result(code)
    else:
        await _respond(
            writer, 400, "Wiser did not connect to your calendar. You can close this tab."
        )
        outcome.set_exception(failure)


async def _respond(writer: asyncio.StreamWriter, status: int, message: str) -> None:
    reasons = {
        200: "OK",
        400: "Bad Request",
        404: "Not Found",
        405: "Method Not Allowed",
        409: "Conflict",
    }
    body = (
        "<!doctype html><html><head><meta charset='utf-8'><title>Wiser</title></head>"
        f"<body><p>{message}</p></body></html>"
    ).encode()
    head = (
        f"HTTP/1.1 {status} {reasons[status]}\r\n"
        "Content-Type: text/html; charset=utf-8\r\n"
        f"Content-Length: {len(body)}\r\n"
        # Server.wait_closed() waits for open connections, so none is kept.
        "Connection: close\r\n\r\n"
    ).encode("ascii")
    try:
        writer.write(head + body)
        await writer.drain()
    except (ConnectionError, OSError):
        pass


# ------------------------------------------------------------------ helpers


async def _post(
    client: httpx.AsyncClient,
    url: str,
    *,
    endpoint: str,
    timeout: float,
    data: dict[str, str] | None = None,
    json: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    """One request, mapped to the calendar taxonomy once.

    The token and revoke endpoints take form bodies and freeBusy takes JSON.
    An httpx exception names the URL, which never carries a secret, so
    chaining it is safe.
    """
    try:
        response = await client.post(url, data=data, json=json, headers=headers, timeout=timeout)
    except httpx.TimeoutException as exc:
        raise CalendarTimeoutError(f"{endpoint} timed out after {timeout}s") from exc
    except httpx.HTTPError as exc:
        raise CalendarError(f"{endpoint} failed: {type(exc).__name__}") from exc

    status = response.status_code
    if status >= 400:
        code = _error_code(response)
        # invalid_grant is Google's answer for a refresh token that is
        # revoked, expired or for a client that no longer exists. Retrying
        # cannot help, so it is the reconnect path (M10, SP-AC-5).
        if status == 401 or (status == 400 and code == "invalid_grant"):
            raise CalendarAuthError(f"{endpoint} refused the credential ({status} {code})")
        raise CalendarError(f"{endpoint} returned {status} ({code})")
    if not response.content:
        # The revoke endpoint answers 200 with an empty body on success.
        return {}
    try:
        body = response.json()
    except ValueError as exc:
        raise CalendarError(f"{endpoint} returned a non-JSON body") from exc
    if not isinstance(body, dict):
        raise CalendarError(f"{endpoint} returned a non-object body")
    return body


def _error_code(response: httpx.Response) -> str:
    """Google's short error code, and nothing else from the body.

    OAuth endpoints answer ``{"error": "invalid_grant", ...}`` and the
    Calendar API answers ``{"error": {"errors": [{"reason": ...}], ...}}``.
    """
    try:
        body = response.json()
    except ValueError:
        return "no error code"
    if not isinstance(body, dict):
        return "no error code"
    error = body.get("error")
    if isinstance(error, str):
        return _safe_code(error)
    if isinstance(error, dict):
        details = error.get("errors")
        if isinstance(details, list) and details and isinstance(details[0], dict):
            return _safe_code(str(details[0].get("reason", "")))
        return _safe_code(str(error.get("status", "")).lower())
    return "no error code"


def _safe_code(value: str) -> str:
    return value if _ERROR_CODE.match(value) else "unrecognised error code"


def _as_busy_blocks(body: dict[str, Any]) -> list[BusyBlock]:
    """Contract test 11. A changed or missing field fails loudly rather than
    being read as a free day, which would put a check-in inside a meeting."""
    calendars = body.get("calendars")
    if not isinstance(calendars, dict):
        raise CalendarError("freeBusy returned no calendars")
    primary = calendars.get("primary")
    if primary is None and len(calendars) == 1:
        # Only one calendar was asked for. If Google ever keys the answer by
        # the account's address rather than the alias, that entry is it.
        primary = next(iter(calendars.values()))
    if not isinstance(primary, dict):
        raise CalendarError("freeBusy returned no primary calendar")
    errors = primary.get("errors")
    if errors:
        reason = "unknown"
        if isinstance(errors, list) and errors and isinstance(errors[0], dict):
            reason = _safe_code(str(errors[0].get("reason", "")))
        raise CalendarError(f"freeBusy could not read the primary calendar ({reason})")
    busy = primary.get("busy")
    if not isinstance(busy, list):
        raise CalendarError("freeBusy returned no busy list")
    blocks = []
    for item in busy:
        if not isinstance(item, dict):
            raise CalendarError("freeBusy returned a malformed busy entry")
        blocks.append(
            BusyBlock(start=_as_instant(item.get("start")), end=_as_instant(item.get("end")))
        )
    return blocks


def _as_instant(value: Any) -> datetime:
    """RFC 3339 always carries an offset. A value without one is refused
    rather than guessed, because a guessed zone moves a meeting by hours."""
    if not isinstance(value, str):
        raise CalendarError("freeBusy returned a busy entry with no time")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise CalendarError("freeBusy returned an unreadable time") from exc
    if parsed.tzinfo is None:
        raise CalendarError("freeBusy returned a time with no offset")
    return parsed


def _rfc3339(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _s256(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
