"""Dashboard sign-in: unit cases for token verification.

Numbering follows QA section 12.3 of docs/plans/implementation_plan_dashboard_1.md.
Real ES256 tokens are signed here and verified against a key set served by
``httpx.MockTransport``, so the checks are the library's, not a stub's.
"""

from __future__ import annotations

import json
import time

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec

from wiser.api.auth import AuthError, SupabaseVerifier

URL = "https://project.supabase.test"
EMAIL = "learner@example.com"


def keypair(kid: str):
    private = ec.generate_private_key(ec.SECP256R1())
    jwk = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(private.public_key()))
    jwk.update({"kid": kid, "alg": "ES256", "use": "sig"})
    return private, jwk


def token(private, kid: str, **overrides) -> str:
    claims = {
        "sub": "user-1",
        "email": EMAIL,
        "aud": "authenticated",
        "iss": f"{URL}/auth/v1",
        "exp": int(time.time()) + 600,
        "role": "authenticated",
    }
    claims.update(overrides)
    return jwt.encode(claims, private, algorithm="ES256", headers={"kid": kid})


class KeySet:
    def __init__(self, *jwks: dict) -> None:
        self.keys = list(jwks)
        self.fetches = 0

    def handler(self, request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/auth/v1/.well-known/jwks.json"
        self.fetches += 1
        return httpx.Response(200, json={"keys": self.keys})


def verifier(keyset: KeySet, **kwargs) -> SupabaseVerifier:
    client = httpx.AsyncClient(transport=httpx.MockTransport(keyset.handler))
    return SupabaseVerifier(supabase_url=URL, allowed_email=EMAIL, client=client, **kwargs)


class TestCase1TheTokenSet:
    """DA-AC-1."""

    async def test_a_valid_token_for_the_configured_email_passes(self):
        private, jwk = keypair("k1")
        who = await verifier(KeySet(jwk)).verify(token(private, "k1"))
        assert who.email == EMAIL and who.sub == "user-1"

    async def test_the_email_check_ignores_case(self):
        private, jwk = keypair("k1")
        who = await verifier(KeySet(jwk)).verify(token(private, "k1", email="Learner@Example.com"))
        assert who.email == EMAIL

    @pytest.mark.parametrize(
        ("overrides", "status", "reason"),
        [
            ({"email": "someone@else.com"}, 403, "not_allowed"),
            ({"aud": "anon"}, 401, "invalid"),
            ({"iss": "https://evil.test/auth/v1"}, 401, "invalid"),
            ({"exp": int(time.time()) - 60}, 401, "expired"),
        ],
    )
    async def test_each_bad_claim_is_refused(self, overrides, status, reason):
        private, jwk = keypair("k1")
        with pytest.raises(AuthError) as raised:
            await verifier(KeySet(jwk)).verify(token(private, "k1", **overrides))
        assert (raised.value.status, raised.value.reason) == (status, reason)

    async def test_an_hs256_token_is_refused_whatever_it_claims(self):
        _, jwk = keypair("k1")
        forged = jwt.encode(
            {"sub": "x", "email": EMAIL, "aud": "authenticated", "iss": f"{URL}/auth/v1",
             "exp": int(time.time()) + 600},
            "a-shared-secret-of-sufficient-length-for-hs256",
            algorithm="HS256",
            headers={"kid": "k1"},
        )  # fmt: skip
        with pytest.raises(AuthError) as raised:
            await verifier(KeySet(jwk)).verify(forged)
        assert raised.value.status == 401

    async def test_a_token_signed_by_another_key_is_refused(self):
        _, jwk = keypair("k1")
        stranger, _ = keypair("k1")
        with pytest.raises(AuthError) as raised:
            await verifier(KeySet(jwk)).verify(token(stranger, "k1"))
        assert raised.value.status == 401

    async def test_garbage_is_refused(self):
        _, jwk = keypair("k1")
        with pytest.raises(AuthError):
            await verifier(KeySet(jwk)).verify("not-a-token")


class TestCase2TheKeySet:
    """DA-AC-2: cached, and a rotation picked up with one refetch."""

    async def test_the_key_set_is_cached_between_requests(self):
        private, jwk = keypair("k1")
        keyset = KeySet(jwk)
        check = verifier(keyset)
        for _ in range(3):
            await check.verify(token(private, "k1"))
        assert keyset.fetches == 1

    async def test_a_rotated_key_triggers_one_refetch(self):
        old_private, old_jwk = keypair("k1")
        new_private, new_jwk = keypair("k2")
        keyset = KeySet(old_jwk)
        check = verifier(keyset)
        await check.verify(token(old_private, "k1"))
        keyset.keys = [old_jwk, new_jwk]
        await check.verify(token(new_private, "k2"))
        assert keyset.fetches == 2

    async def test_an_unknown_key_after_a_refetch_is_refused(self):
        _, jwk = keypair("k1")
        stranger, _ = keypair("k9")
        keyset = KeySet(jwk)
        with pytest.raises(AuthError) as raised:
            await verifier(keyset).verify(token(stranger, "k9"))
        assert raised.value.reason == "unknown_key"

    async def test_an_expired_cache_is_refetched(self):
        private, jwk = keypair("k1")
        keyset = KeySet(jwk)
        check = verifier(keyset, cache_seconds=0)
        await check.verify(token(private, "k1"))
        await check.verify(token(private, "k1"))
        assert keyset.fetches == 2
