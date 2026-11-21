"""The refresh token at rest (ADR 0015 decision 4).

Fernet from the ``cryptography`` package, keyed by
``WISER_TOKEN_ENCRYPTION_KEY``. A leaked backup does not leak a working token.
A token that will not decrypt with the current key is treated as disconnected
by the caller, which then asks the learner once to reconnect (SP-AC-5).
"""

from __future__ import annotations

from cryptography.fernet import Fernet, InvalidToken


class TokenCipherError(Exception):
    """No key is configured, or the stored token will not decrypt with it."""


class TokenCipher:
    def __init__(self, key: str) -> None:
        if not key:
            raise TokenCipherError("WISER_TOKEN_ENCRYPTION_KEY is not set")
        try:
            self._fernet = Fernet(key.encode("ascii"))
        except (ValueError, TypeError) as exc:
            raise TokenCipherError("WISER_TOKEN_ENCRYPTION_KEY is not a Fernet key") from exc

    @staticmethod
    def generate_key() -> str:
        return Fernet.generate_key().decode("ascii")

    def encrypt(self, plaintext: str) -> bytes:
        return self._fernet.encrypt(plaintext.encode("utf-8"))

    def decrypt(self, ciphertext: bytes) -> str:
        try:
            return self._fernet.decrypt(bytes(ciphertext)).decode("utf-8")
        except InvalidToken as exc:
            raise TokenCipherError("the stored calendar token does not decrypt") from exc
