"""Dashboard sign-in: Supabase access tokens verified against the JWKS.

ADR 0022 decision 7. Supabase issues the token after an email OTP sign-in;
this module only verifies it. The key set is fetched with async httpx and
cached for at most parameter 57 (Supabase's own edge cache is ten minutes).
Only ES256 and RS256 are accepted, never HS256. The signature, ``exp``,
``aud``, ``iss`` and ``email`` are checked, and only the configured email
gets through. A token with an unknown ``kid`` triggers one refetch, so a key
rotation is picked up without a restart.

Verification is pure CPU once the key is in hand, so it runs inline.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Protocol

import httpx
import jwt

from wiser.logging import get_logger

log = get_logger(__name__)

ALLOWED_ALGORITHMS = frozenset({"ES256", "RS256"})
AUDIENCE = "authenticated"


@dataclass(frozen=True)
class Identity:
    sub: str
    email: str


class AuthError(Exception):
    """``status`` is 401 for a token that is not valid, 403 for a valid
    token for someone else. ``reason`` is recorded, never the token."""

    def __init__(self, status: int, reason: str) -> None:
        super().__init__(reason)
        self.status = status
        self.reason = reason


class TokenVerifier(Protocol):
    async def verify(self, token: str) -> Identity: ...


# Dashboard M17. The only token the development verifier accepts.
DEV_TOKEN = "wiser-dev-token"  # noqa: S105  a fixed development value, refused in production


class DevTokenVerifier:
    """Dashboard M17: local development without Supabase. Accepts the one
    fixed development token as the configured email and nothing else.
    Configuration refuses it in production (``WISER_DASHBOARD_FAKES``)."""

    def __init__(self, *, email: str) -> None:
        self._email = email

    async def verify(self, token: str) -> Identity:
        if token != DEV_TOKEN:
            raise AuthError(401, "invalid_token")
        return Identity(sub="dev", email=self._email)


class SupabaseVerifier:
    def __init__(
        self,
        *,
        supabase_url: str,
        allowed_email: str,
        cache_seconds: int = 600,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        base = supabase_url.rstrip("/")
        self._jwks_url = f"{base}/auth/v1/.well-known/jwks.json"
        self._issuer = f"{base}/auth/v1"
        self._allowed = allowed_email.strip().lower()
        self._cache_seconds = cache_seconds
        self._client = client or httpx.AsyncClient(timeout=10.0)
        self._keys: dict[str, Any] = {}
        self._fetched_at = 0.0

    async def _refresh(self) -> None:
        try:
            response = await self._client.get(self._jwks_url)
            response.raise_for_status()
            body = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            log.warning("could not fetch the Supabase key set", extra={"error": type(exc).__name__})
            raise AuthError(401, "jwks_unavailable") from None
        keys: dict[str, Any] = {}
        for jwk in body.get("keys", []) if isinstance(body, dict) else []:
            if jwk.get("alg") in ALLOWED_ALGORITHMS and jwk.get("kid"):
                try:
                    keys[jwk["kid"]] = jwt.PyJWK(jwk)
                except jwt.PyJWKError:
                    continue
        self._keys = keys
        self._fetched_at = time.monotonic()

    async def _key(self, kid: str) -> Any:
        stale = time.monotonic() - self._fetched_at > self._cache_seconds
        if stale or not self._keys:
            await self._refresh()
        if kid not in self._keys:
            # A rotation: refetch once before refusing.
            await self._refresh()
        key = self._keys.get(kid)
        if key is None:
            raise AuthError(401, "unknown_key")
        return key

    async def verify(self, token: str) -> Identity:
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError:
            raise AuthError(401, "malformed") from None
        algorithm = header.get("alg")
        if algorithm not in ALLOWED_ALGORITHMS:
            raise AuthError(401, "algorithm")
        key = await self._key(str(header.get("kid") or ""))
        if key.algorithm_name != algorithm:
            raise AuthError(401, "algorithm")
        try:
            claims = jwt.decode(
                token,
                key.key,
                algorithms=[algorithm],
                audience=AUDIENCE,
                issuer=self._issuer,
                options={"require": ["exp", "sub", "aud", "iss"]},
            )
        except jwt.ExpiredSignatureError:
            raise AuthError(401, "expired") from None
        except jwt.PyJWTError:
            raise AuthError(401, "invalid") from None
        email = str(claims.get("email") or "").strip().lower()
        if not email or email != self._allowed:
            log.warning("a dashboard sign-in for another account was refused")
            raise AuthError(403, "not_allowed")
        return Identity(sub=str(claims["sub"]), email=email)

    async def close(self) -> None:
        await self._client.aclose()
