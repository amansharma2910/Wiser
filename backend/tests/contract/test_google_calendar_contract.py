"""Contract tests for the Google Calendar adapter (ADR 0015).

Slot-picker automated test case 11, plus the adapter halves of SP-AC-4,
SP-AC-5, SP-AC-11, SP-AC-12 and SP-AC-14. Every other slot-picker test runs
against the fake calendar. These run the production adapter and the loopback
OAuth helpers against recorded response bodies through ``httpx.MockTransport``,
so the suite stays offline and needs no Google credential (SP-AC-14).

**Provenance, stated plainly.** The ``google_*.json`` fixtures are built from
Google's documented response shapes for the OAuth token endpoint and
``freebusy.query``, the same basis the Phase 1 and Phase 2 vendor fixtures
used. They have not been captured from a live call, because the OAuth client
did not exist when they were written. Re-recording them from the first real
call is the obligation ADR 0015 records, and until then these tests bound the
shape rather than confirm it.

The loopback tests bind a real socket on 127.0.0.1 and drive it with a real
HTTP client, because the listener is the thing under test. Nothing leaves the
machine.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit
from zoneinfo import ZoneInfo

import httpx
import pytest

from wiser.calendar.base import (
    FREEBUSY_SCOPE,
    BusyBlock,
    CalendarAdapter,
    CalendarAuthError,
    CalendarError,
    CalendarTimeoutError,
)
from wiser.calendar.google import (
    GoogleCalendarAdapter,
    build_authorization_url,
    exchange_code,
    new_pkce_pair,
    run_loopback_flow,
)
from wiser.config import Settings

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
CLIENT_ID = "contract-test.apps.googleusercontent.com"
CLIENT_SECRET = "CONTRACT-TEST-CLIENT-SECRET-NOT-A-REAL-CREDENTIAL"  # secret-scan:allow
REFRESH_TOKEN = "1//not-a-real-refresh-token-CONTRACT"  # secret-scan:allow
ACCESS_TOKEN = "ya29.not-a-real-access-token"  # secret-scan:allow
AUTH_CODE = "4/not-a-real-authorisation-code"  # secret-scan:allow

TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
FREEBUSY_URL = "https://www.googleapis.com/calendar/v3/freeBusy"

START = datetime(2026, 11, 22, 0, 0, tzinfo=UTC)
END = datetime(2026, 11, 23, 0, 0, tzinfo=UTC)


def fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text())


def settings(**overrides: Any) -> Settings:
    return Settings(
        _env_file=None,
        google_client_id=CLIENT_ID,
        google_client_secret=CLIENT_SECRET,
        **overrides,
    )


Reply = tuple[int, Any] | Exception


class Google:
    """A recorded Google, routed by URL. Each endpoint answers with a status
    and a JSON body, raises an httpx exception, or sleeps first when given a
    delay. Every request is kept for the assertions."""

    def __init__(
        self,
        *,
        token: Reply | None = None,
        freebusy: Reply | None = None,
        revoke: Reply = (200, b""),
        delay: float = 0.0,
    ) -> None:
        self.replies: dict[str, Reply] = {
            TOKEN_URL: token or (200, fixture_token()),
            FREEBUSY_URL: freebusy or (200, fixture_freebusy()),
            REVOKE_URL: revoke,
        }
        self.delay = delay
        self.requests: list[httpx.Request] = []

    async def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.delay:
            await asyncio.sleep(self.delay)
        reply = self.replies.get(str(request.url.copy_with(query=None)))
        if reply is None:
            return httpx.Response(404, json={"error": "not_found"})
        if isinstance(reply, Exception):
            raise reply
        status, body = reply
        if isinstance(body, bytes):
            return httpx.Response(status, content=body)
        return httpx.Response(status, json=body)

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handler))

    def adapter(self, **overrides: Any) -> GoogleCalendarAdapter:
        return GoogleCalendarAdapter(settings(**overrides), client=self.client())

    def form(self, index: int) -> dict[str, str]:
        return {k: v[0] for k, v in parse_qs(self.requests[index].content.decode()).items()}

    def body(self, index: int) -> dict[str, Any]:
        return json.loads(self.requests[index].content)


def fixture_token() -> dict[str, Any]:
    return fixture("google_token_refresh_response.json")


def fixture_freebusy() -> dict[str, Any]:
    return fixture("google_freebusy_response.json")


def s256(verifier: str) -> str:
    """RFC 7636 section 4.2, written out independently of the adapter."""
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


def exception_chain(exc: BaseException) -> list[BaseException]:
    seen: list[BaseException] = []
    current: BaseException | None = exc
    while current is not None and current not in seen:
        seen.append(current)
        current = current.__cause__ or current.__context__
    return seen


# --------------------------------------------------------------- case 11


class TestCase11AFreeBusyResponseParses:
    """A recorded token refresh and freeBusy response parse into busy blocks,
    timezone aware, and nothing else."""

    async def test_two_busy_blocks_parse(self):
        google = Google()

        blocks = await google.adapter().busy(refresh_token=REFRESH_TOKEN, start=START, end=END)

        assert blocks == [
            BusyBlock(
                start=datetime(2026, 11, 22, 12, 30, tzinfo=UTC),
                end=datetime(2026, 11, 22, 13, 30, tzinfo=UTC),
            ),
            BusyBlock(
                start=datetime(2026, 11, 22, 12, 30, tzinfo=UTC),
                end=datetime(2026, 11, 22, 13, 45, tzinfo=UTC),
            ),
        ]

    async def test_every_block_is_timezone_aware_and_keeps_its_offset(self):
        """Google answers in UTC unless asked otherwise, but an offset form
        is valid RFC 3339 and must compare correctly with a Z form."""
        blocks = await Google().adapter().busy(refresh_token=REFRESH_TOKEN, start=START, end=END)

        assert all(b.start.tzinfo is not None and b.end.tzinfo is not None for b in blocks)
        assert blocks[1].start.utcoffset().total_seconds() == 5.5 * 3600
        assert blocks[1].start == blocks[0].start

    async def test_the_window_is_sent_as_utc_rfc_3339(self):
        google = Google()
        kolkata = ZoneInfo("Asia/Kolkata")

        await google.adapter().busy(
            refresh_token=REFRESH_TOKEN,
            start=datetime(2026, 11, 22, 18, 0, tzinfo=kolkata),
            end=datetime(2026, 11, 22, 21, 0, tzinfo=kolkata),
        )

        body = google.body(1)
        assert body["timeMin"] == "2026-11-22T12:30:00Z"
        assert body["timeMax"] == "2026-11-22T15:30:00Z"
        assert body["items"] == [{"id": "primary"}]

    async def test_the_refresh_token_is_exchanged_and_the_access_token_used(self):
        google = Google()

        await google.adapter().busy(refresh_token=REFRESH_TOKEN, start=START, end=END)

        assert google.form(0) == {
            "grant_type": "refresh_token",
            "refresh_token": REFRESH_TOKEN,
            "client_id": CLIENT_ID,
            "client_secret": CLIENT_SECRET,
        }
        assert google.requests[1].headers["authorization"] == f"Bearer {ACCESS_TOKEN}"

    async def test_an_empty_busy_list_is_a_free_day(self):
        payload = fixture_freebusy()
        payload["calendars"]["primary"]["busy"] = []

        blocks = await (
            Google(freebusy=(200, payload))
            .adapter()
            .busy(refresh_token=REFRESH_TOKEN, start=START, end=END)
        )

        assert blocks == []

    async def test_naive_instants_are_refused_before_any_request(self):
        google = Google()

        with pytest.raises(ValueError, match="timezone aware"):
            await google.adapter().busy(
                refresh_token=REFRESH_TOKEN, start=datetime(2026, 11, 22), end=END
            )
        assert google.requests == []

    async def test_a_busy_time_without_an_offset_fails_loudly(self):
        """A guessed zone would move a meeting by hours."""
        payload = fixture_freebusy()
        payload["calendars"]["primary"]["busy"][0]["start"] = "2026-11-22T12:30:00"

        with pytest.raises(CalendarError, match="no offset"):
            await (
                Google(freebusy=(200, payload))
                .adapter()
                .busy(refresh_token=REFRESH_TOKEN, start=START, end=END)
            )

    @pytest.mark.parametrize(
        "payload",
        [
            {"kind": "calendar#freeBusy"},
            {"calendars": {"primary": {}}},
            {"calendars": {"primary": {"busy": [{"start": "2026-11-22T12:30:00Z"}]}}},
        ],
    )
    async def test_a_missing_field_fails_loudly_rather_than_reading_as_free(self, payload):
        with pytest.raises(CalendarError):
            await (
                Google(freebusy=(200, payload))
                .adapter()
                .busy(refresh_token=REFRESH_TOKEN, start=START, end=END)
            )

    async def test_the_adapter_satisfies_the_port(self):
        assert isinstance(Google().adapter(), CalendarAdapter)

    async def test_the_fake_returns_the_same_neutral_type(self):
        """A test that passes because the fake behaves differently from the
        vendor is a failed test."""
        from wiser.calendar.fake import FakeCalendarAdapter

        fake = FakeCalendarAdapter()
        fake.busy_between(START, END)

        real = await Google().adapter().busy(refresh_token=REFRESH_TOKEN, start=START, end=END)
        scripted = await fake.busy(refresh_token=REFRESH_TOKEN, start=START, end=END)

        assert all(type(b) is BusyBlock for b in real + scripted)


class TestCase11ErrorEnvelopesMapToTheRightClass:
    """SP-AC-4 and SP-AC-5 at the adapter: every failure is a CalendarError,
    and only a refused credential is the reconnect class."""

    async def test_invalid_grant_is_the_auth_class(self):
        google = Google(token=(400, fixture("google_error_invalid_grant.json")))

        with pytest.raises(CalendarAuthError, match="invalid_grant"):
            await google.adapter().busy(refresh_token=REFRESH_TOKEN, start=START, end=END)
        assert len(google.requests) == 1

    async def test_a_401_from_the_token_endpoint_is_the_auth_class(self):
        google = Google(token=(401, {"error": "invalid_client"}))

        with pytest.raises(CalendarAuthError):
            await google.adapter().busy(refresh_token=REFRESH_TOKEN, start=START, end=END)

    async def test_a_401_from_free_busy_is_the_auth_class(self):
        error = {"error": {"code": 401, "status": "UNAUTHENTICATED", "message": "Invalid"}}
        google = Google(freebusy=(401, error))

        with pytest.raises(CalendarAuthError):
            await google.adapter().busy(refresh_token=REFRESH_TOKEN, start=START, end=END)

    async def test_another_400_from_the_token_endpoint_is_not_the_auth_class(self):
        google = Google(token=(400, {"error": "invalid_request"}))

        with pytest.raises(CalendarError) as raised:
            await google.adapter().busy(refresh_token=REFRESH_TOKEN, start=START, end=END)
        assert type(raised.value) is CalendarError

    @pytest.mark.parametrize("status", [403, 429, 500, 503])
    async def test_other_free_busy_statuses_are_plain_calendar_errors(self, status):
        error = {"error": {"code": status, "errors": [{"reason": "rateLimitExceeded"}]}}
        google = Google(freebusy=(status, error))

        with pytest.raises(CalendarError) as raised:
            await google.adapter().busy(refresh_token=REFRESH_TOKEN, start=START, end=END)
        assert type(raised.value) is CalendarError

    async def test_a_per_calendar_error_is_a_calendar_error(self):
        """freeBusy answers 200 with an errors list when it cannot read a
        calendar. Reading that as an empty busy list would call the day free."""
        google = Google(freebusy=(200, fixture("google_freebusy_calendar_error.json")))

        with pytest.raises(CalendarError, match="notFound") as raised:
            await google.adapter().busy(refresh_token=REFRESH_TOKEN, start=START, end=END)
        assert type(raised.value) is CalendarError

    @pytest.mark.parametrize("endpoint", ["token", "freebusy"])
    async def test_a_read_timeout_is_the_timeout_class(self, endpoint):
        timeout = httpx.ReadTimeout("slow")
        google = Google(**{endpoint: timeout})

        with pytest.raises(CalendarTimeoutError):
            await google.adapter().busy(refresh_token=REFRESH_TOKEN, start=START, end=END)

    async def test_the_bound_covers_the_whole_call(self):
        """SP-AC-4 is no answer within parameter 31's bound for the pick, not
        per request, so two slow requests cannot add up to twice the budget."""
        google = Google(delay=0.2)

        with pytest.raises(CalendarTimeoutError):
            await google.adapter(calendar_timeout_seconds=0.05).busy(
                refresh_token=REFRESH_TOKEN, start=START, end=END
            )

    async def test_a_connection_failure_is_a_calendar_error(self):
        google = Google(token=httpx.ConnectError("refused"))

        with pytest.raises(CalendarError) as raised:
            await google.adapter().busy(refresh_token=REFRESH_TOKEN, start=START, end=END)
        assert type(raised.value) is CalendarError

    async def test_a_non_json_body_is_a_calendar_error(self):
        google = Google(freebusy=(200, b"<html>502 Bad Gateway</html>"))

        with pytest.raises(CalendarError, match="non-JSON"):
            await google.adapter().busy(refresh_token=REFRESH_TOKEN, start=START, end=END)


# -------------------------------------------------------------- SP-AC-12


class TestSPAC12OnlyAvailabilityIsRead:
    async def test_only_the_token_and_free_busy_endpoints_are_called(self):
        google = Google()

        await google.adapter().busy(refresh_token=REFRESH_TOKEN, start=START, end=END)

        assert [(r.method, str(r.url)) for r in google.requests] == [
            ("POST", TOKEN_URL),
            ("POST", FREEBUSY_URL),
        ]

    async def test_the_request_bodies_name_no_event_fields(self):
        """freeBusy takes a window and calendar IDs and nothing else. Any
        other key would be a request for something beyond availability."""
        google = Google()

        await google.adapter().busy(refresh_token=REFRESH_TOKEN, start=START, end=END)

        assert set(google.body(1)) == {"timeMin", "timeMax", "items"}
        assert set(google.form(0)) == {"grant_type", "refresh_token", "client_id", "client_secret"}
        for request in google.requests:
            text = request.content.decode().lower()
            for word in ("event", "summary", "attendee", "description", "fields"):
                assert word not in text

    async def test_no_secret_travels_in_a_url(self):
        """httpx logs request URLs, so a token in one would reach the log."""
        google = Google()
        adapter = google.adapter()

        await adapter.busy(refresh_token=REFRESH_TOKEN, start=START, end=END)
        await adapter.revoke(refresh_token=REFRESH_TOKEN)

        for request in google.requests:
            assert REFRESH_TOKEN not in str(request.url)
            assert ACCESS_TOKEN not in str(request.url)


# -------------------------------------------------------------- SP-AC-11


class TestSPAC11TheConnectionAsksForAsLittleAsPossible:
    def url_params(self, url: str) -> dict[str, list[str]]:
        return parse_qs(urlsplit(url).query)

    def test_the_scope_is_exactly_free_busy(self):
        """A broader scope would still work, so only the exact string can
        catch a regression (QA section 12.2)."""
        url = build_authorization_url(
            settings(), redirect_uri="http://127.0.0.1:5000", challenge="c", state="s"
        )

        params = self.url_params(url)
        assert params["scope"] == ["https://www.googleapis.com/auth/calendar.freebusy"]
        assert params["scope"] == [FREEBUSY_SCOPE]
        assert "include_granted_scopes" not in params

    def test_the_url_asks_for_an_offline_pkce_code(self):
        url = build_authorization_url(
            settings(), redirect_uri="http://127.0.0.1:5000", challenge="abc", state="xyz"
        )

        assert url.startswith("https://accounts.google.com/o/oauth2/v2/auth?")
        params = self.url_params(url)
        assert params["client_id"] == [CLIENT_ID]
        assert params["response_type"] == ["code"]
        assert params["access_type"] == ["offline"]
        assert params["prompt"] == ["consent"]
        assert params["code_challenge"] == ["abc"]
        assert params["code_challenge_method"] == ["S256"]
        assert params["state"] == ["xyz"]
        assert params["redirect_uri"] == ["http://127.0.0.1:5000"]

    def test_the_challenge_is_the_s256_of_the_verifier(self):
        verifier, challenge = new_pkce_pair()

        assert challenge == s256(verifier)
        assert 43 <= len(verifier) <= 128
        assert set(verifier) <= set(
            "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~"
        )

    def test_each_pair_is_fresh(self):
        assert new_pkce_pair()[0] != new_pkce_pair()[0]

    async def test_the_loopback_flow_redirects_to_127_0_0_1_with_a_challenge(self):
        flow = LoopbackHarness()

        await flow.run()

        redirect = urlsplit(flow.params["redirect_uri"][0])
        assert redirect.scheme == "http"
        assert redirect.hostname == "127.0.0.1"
        assert redirect.port and redirect.port > 0
        assert flow.params["scope"] == [FREEBUSY_SCOPE]
        assert flow.params["code_challenge_method"] == ["S256"]


# ------------------------------------------------------- loopback, M7


class LoopbackHarness:
    """Plays the browser. ``open_browser`` records the consent URL and then
    sends Google's redirect to the listener from a task, the way a browser
    would arrive a moment later."""

    def __init__(
        self,
        *,
        answer: dict[str, str] | None = None,
        token: Reply | None = None,
        timeout_seconds: float = 5,
        send: bool = True,
        favicon_first: bool = False,
    ) -> None:
        self.answer = answer
        self.google = Google(
            token=token
            or (200, {**fixture_token(), "refresh_token": REFRESH_TOKEN, "scope": FREEBUSY_SCOPE})
        )
        self.timeout_seconds = timeout_seconds
        self.send = send
        self.favicon_first = favicon_first
        self.params: dict[str, list[str]] = {}
        self.pages: list[httpx.Response] = []
        self._tasks: list[asyncio.Task[None]] = []

    def open_browser(self, url: str) -> bool:
        self.params = parse_qs(urlsplit(url).query)
        if self.send:
            self._tasks.append(asyncio.get_running_loop().create_task(self._arrive()))
        return True

    async def _arrive(self) -> None:
        redirect = self.params["redirect_uri"][0]
        # The real state is filled in unless the test supplies its own.
        answer = {"state": self.params["state"][0], **(self.answer or {"code": AUTH_CODE})}
        async with httpx.AsyncClient(trust_env=False) as browser:
            if self.favicon_first:
                self.pages.append(await browser.get(f"{redirect}/favicon.ico"))
            self.pages.append(await browser.get(f"{redirect}/?{urlencode(answer)}"))

    async def run(self) -> str:
        try:
            return await run_loopback_flow(
                settings(),
                open_browser=self.open_browser,
                timeout_seconds=self.timeout_seconds,
                client=self.google.client(),
            )
        finally:
            await asyncio.gather(*self._tasks, return_exceptions=True)


class TestM7TheLoopbackFlow:
    async def test_a_granted_consent_returns_the_refresh_token(self):
        flow = LoopbackHarness()

        assert await flow.run() == REFRESH_TOKEN
        assert flow.pages[-1].status_code == 200
        assert "close this tab" in flow.pages[-1].text

    async def test_the_code_is_exchanged_with_the_matching_verifier(self):
        """The verifier sent at exchange must be the one the challenge in the
        consent URL was derived from, and the redirect must match exactly."""
        flow = LoopbackHarness()

        await flow.run()

        form = flow.google.form(0)
        assert str(flow.google.requests[0].url) == TOKEN_URL
        assert form["grant_type"] == "authorization_code"
        assert form["code"] == AUTH_CODE
        assert s256(form["code_verifier"]) == flow.params["code_challenge"][0]
        assert form["redirect_uri"] == flow.params["redirect_uri"][0]
        assert form["client_id"] == CLIENT_ID
        assert form["client_secret"] == CLIENT_SECRET

    async def test_a_favicon_request_does_not_end_the_flow(self):
        flow = LoopbackHarness(favicon_first=True)

        assert await flow.run() == REFRESH_TOKEN
        assert flow.pages[0].status_code == 404

    async def test_a_consent_screen_closed_without_granting_is_a_clear_auth_error(self):
        flow = LoopbackHarness(answer={"error": "access_denied"})

        with pytest.raises(CalendarAuthError, match="closed without granting"):
            await flow.run()
        assert flow.google.requests == []
        assert "close this tab" in flow.pages[-1].text

    async def test_a_mismatched_state_is_refused_and_the_code_never_exchanged(self):
        flow = LoopbackHarness(answer={"code": AUTH_CODE, "state": "forged"})

        with pytest.raises(CalendarAuthError, match="did not match") as raised:
            await flow.run()
        assert flow.google.requests == []
        assert AUTH_CODE not in str(raised.value)

    async def test_no_answer_in_time_is_a_clear_auth_error(self):
        flow = LoopbackHarness(send=False, timeout_seconds=0.1)

        with pytest.raises(CalendarAuthError, match="no answer from the Google consent page"):
            await flow.run()

    async def test_the_listener_is_gone_after_the_flow(self):
        flow = LoopbackHarness()
        await flow.run()
        redirect = flow.params["redirect_uri"][0]

        async with httpx.AsyncClient(trust_env=False) as browser:
            with pytest.raises(httpx.ConnectError):
                await browser.get(redirect)


class TestExchangeCode:
    async def exchange(self, google: Google) -> str:
        return await exchange_code(
            settings(),
            code=AUTH_CODE,
            verifier="v" * 43,
            redirect_uri="http://127.0.0.1:5000",
            client=google.client(),
        )

    async def test_a_response_with_no_refresh_token_is_an_auth_error(self):
        google = Google(token=(200, fixture_token()))

        with pytest.raises(CalendarAuthError, match="no refresh token"):
            await self.exchange(google)

    async def test_an_unticked_calendar_permission_is_an_auth_error(self):
        """Granular consent lets the learner finish the flow without the
        scope. That token would only fail later, on the first pick."""
        body = {**fixture_token(), "refresh_token": REFRESH_TOKEN, "scope": "openid"}

        with pytest.raises(CalendarAuthError, match="permission was not granted"):
            await self.exchange(Google(token=(200, body)))

    async def test_an_invalid_grant_at_exchange_is_an_auth_error(self):
        google = Google(token=(400, fixture("google_error_invalid_grant.json")))

        with pytest.raises(CalendarAuthError):
            await self.exchange(google)


# -------------------------------------------------------------- SP-AC-13


class TestRevoke:
    async def test_revoke_posts_the_token_in_the_body(self):
        google = Google()

        await google.adapter().revoke(refresh_token=REFRESH_TOKEN)

        assert len(google.requests) == 1
        assert google.requests[0].method == "POST"
        assert str(google.requests[0].url) == REVOKE_URL
        assert google.form(0) == {"token": REFRESH_TOKEN}

    async def test_an_already_revoked_token_raises_a_calendar_error(self):
        """The port says revoke raises on failure. Whether disconnect still
        deletes the row is the caller's decision (SP-AC-13)."""
        google = Google(revoke=(400, {"error": "invalid_token"}))

        with pytest.raises(CalendarError, match="invalid_token") as raised:
            await google.adapter().revoke(refresh_token=REFRESH_TOKEN)
        assert type(raised.value) is CalendarError

    async def test_a_revoke_timeout_is_the_timeout_class(self):
        google = Google(revoke=httpx.ReadTimeout("slow"))

        with pytest.raises(CalendarTimeoutError):
            await google.adapter().revoke(refresh_token=REFRESH_TOKEN)

    async def test_close_leaves_an_injected_client_open(self):
        client = Google().client()

        await GoogleCalendarAdapter(settings(), client=client).close()

        assert not client.is_closed


# -------------------------------------------------------------- SP-AC-10


ECHOING_ERROR = {
    "error": f"invalid_grant {REFRESH_TOKEN}",
    "error_description": f"Bad token {REFRESH_TOKEN} {ACCESS_TOKEN} {AUTH_CODE}",
}


class TestSPAC10NoSecretInAnExceptionMessage:
    """SP-AC-10 scans logs for token plaintext, and an exception message is
    the likeliest way for one to get there. The echoing body is adversarial:
    Google is not known to echo a token, but nothing here relies on that."""

    @pytest.mark.parametrize(
        "google",
        [
            Google(token=(400, fixture("google_error_invalid_grant.json"))),
            Google(token=(400, ECHOING_ERROR)),
            Google(token=(500, ECHOING_ERROR)),
            Google(freebusy=(401, ECHOING_ERROR)),
            Google(freebusy=(200, fixture("google_freebusy_calendar_error.json"))),
            Google(token=httpx.ReadTimeout(f"slow {REFRESH_TOKEN}")),
            Google(freebusy=httpx.ReadTimeout("slow")),
            Google(freebusy=(200, b"not json")),
        ],
        ids=[
            "invalid-grant",
            "echoing-400",
            "echoing-500",
            "echoing-401",
            "per-calendar-error",
            "token-timeout",
            "freebusy-timeout",
            "non-json",
        ],
    )
    async def test_busy_failures_carry_no_token(self, google):
        with pytest.raises(CalendarError) as raised:
            await google.adapter().busy(refresh_token=REFRESH_TOKEN, start=START, end=END)

        self.assert_clean(raised.value, wrapped_httpx=True)

    async def test_revoke_failures_carry_no_token(self):
        google = Google(revoke=(400, ECHOING_ERROR))

        with pytest.raises(CalendarError) as raised:
            await google.adapter().revoke(refresh_token=REFRESH_TOKEN)

        self.assert_clean(raised.value)

    async def test_exchange_failures_carry_no_code_or_token(self):
        with pytest.raises(CalendarError) as raised:
            await exchange_code(
                settings(),
                code=AUTH_CODE,
                verifier="v" * 43,
                redirect_uri="http://127.0.0.1:5000",
                client=Google(token=(400, ECHOING_ERROR)).client(),
            )

        self.assert_clean(raised.value)

    def assert_clean(self, exc: BaseException, *, wrapped_httpx: bool = False) -> None:
        """The adapter's own messages are checked down the chain. A test
        double's httpx exception text is its own, so the adapter's wrapper is
        what must not repeat it."""
        for link in exception_chain(exc):
            if wrapped_httpx and isinstance(link, httpx.HTTPError):
                continue
            for secret in (REFRESH_TOKEN, ACCESS_TOKEN, AUTH_CODE, CLIENT_SECRET):
                assert secret not in str(link)
                assert secret not in repr(link)
