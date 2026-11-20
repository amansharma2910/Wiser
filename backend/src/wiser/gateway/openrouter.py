"""The OpenRouter client (ADR 0008).

The only module in the system that knows what an OpenRouter response looks
like. Everything it returns is a wiser.models type.

There is no SDK here on purpose. All three Phase 1 vendor integrations,
Telegram, PostHog and Resend, are hand-rolled on httpx with an injectable
client and an ``_owns_client`` flag, a private ``_call`` that maps status
codes to a small taxonomy once, and recorded fixtures replayed through
``httpx.MockTransport`` for the contract tests. Deviating here would be the
choice that needed justifying.

Two provider facts shape this file:

* The usage object carries a ``cost`` field, in USD, on every response. That
  is what the account was charged, so it is what the ledger records.
* Structured output is requested as a strict ``json_schema`` response format.
  The model still returns the object as the message content, so the result is
  parsed from text rather than from a separate field.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any

import httpx

from wiser.gateway.base import (
    ModelAuthError,
    ModelConfigError,
    ModelError,
    ModelTransientError,
)
from wiser.logging import get_logger
from wiser.models import CostSource, ModelMessage, ModelResponse, ModelUsage

log = get_logger(__name__)


class OpenRouterClient:
    name = "openrouter"

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = "https://openrouter.ai/api/v1",
        client: httpx.AsyncClient | None = None,
        timeout: float = 60.0,
        referer: str = "https://github.com/wiser",
        title: str = "Wiser",
    ) -> None:
        if not api_key:
            raise ValueError("an OpenRouter API key is required")
        self._key = api_key
        self._base = base_url.rstrip("/")
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=timeout)
        # OpenRouter attributes usage to an application through these two.
        # They are not credentials and are safe to log.
        self._referer = referer
        self._title = title

    async def complete(
        self,
        *,
        model: str,
        messages: list[ModelMessage],
        schema: dict[str, Any] | None = None,
        schema_name: str = "result",
        timeout: float = 60.0,
        max_output_tokens: int = 4000,
    ) -> ModelResponse:
        payload: dict[str, Any] = {
            "model": model,
            "messages": [{"role": m.role, "content": m.content} for m in messages],
            "max_tokens": max_output_tokens,
            # Ask for the cost explicitly rather than hoping for it. ADR 0008
            # makes the provider's number authoritative, so this is the field
            # the whole accounting path rests on.
            "usage": {"include": True},
        }
        if schema is not None:
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": schema_name, "strict": True, "schema": schema},
            }

        body = await self._call("chat/completions", payload, timeout=timeout)
        return self._as_response(body, requested_model=model)

    # ------------------------------------------------------------- plumbing

    async def _call(self, path: str, payload: dict[str, Any], *, timeout: float) -> dict[str, Any]:
        url = f"{self._base}/{path}"
        headers = {
            "Authorization": f"Bearer {self._key}",
            "HTTP-Referer": self._referer,
            "X-Title": self._title,
        }
        try:
            response = await self._client.post(url, json=payload, headers=headers, timeout=timeout)
        except httpx.TimeoutException as exc:
            raise ModelTransientError(f"{path} timed out after {timeout}s") from exc
        except httpx.HTTPError as exc:
            raise ModelTransientError(f"{path} failed: {type(exc).__name__}") from exc

        if response.status_code in (401, 403):
            raise ModelAuthError(f"OpenRouter rejected the API key ({response.status_code})")
        if response.status_code == 429 or 500 <= response.status_code < 600:
            raise ModelTransientError(f"{path} returned {response.status_code}")
        if response.status_code >= 400:
            raise ModelConfigError(f"{path} returned {response.status_code}: {_detail(response)}")

        try:
            body = response.json()
        except ValueError as exc:
            raise ModelError(f"{path} returned a non-JSON body") from exc
        if not isinstance(body, dict):
            raise ModelError(f"{path} returned a non-object body")
        # OpenRouter can return 200 with an error envelope, for example when a
        # model is unavailable. Swallowing that would hand the caller an empty
        # completion and call it success.
        if "error" in body and body.get("error"):
            error = body["error"] if isinstance(body["error"], dict) else {}
            code = error.get("code")
            message = str(error.get("message", "unknown error"))
            if code in (401, 403):
                raise ModelAuthError(message)
            if code == 429 or (isinstance(code, int) and 500 <= code < 600):
                raise ModelTransientError(message)
            raise ModelConfigError(message)
        return body

    def _as_response(self, body: dict[str, Any], *, requested_model: str) -> ModelResponse:
        choices = body.get("choices")
        if not isinstance(choices, list) or not choices:
            # Contract test 17: a changed or missing field fails loudly. A
            # silent default here would be an empty syllabus presented as real.
            raise ModelError("chat/completions returned no choices")
        message = choices[0].get("message") or {}
        content = message.get("content")
        if not isinstance(content, str):
            raise ModelError("chat/completions returned no message content")

        usage_body = body.get("usage") or {}
        tokens_in = _as_int(usage_body.get("prompt_tokens"))
        tokens_out = _as_int(usage_body.get("completion_tokens"))
        cost = _as_decimal(usage_body.get("cost"))
        usage = ModelUsage(
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            cost_usd=cost,
            cost_source=CostSource.PROVIDER if cost is not None else CostSource.UNKNOWN,
        )
        return ModelResponse(
            text=content,
            model=str(body.get("model") or requested_model),
            usage=usage,
        )

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()


def _detail(response: httpx.Response) -> str:
    """A short, safe description of a failure.

    M12 forbids prompts and completions reaching the log, and an error body
    can echo the request back, so this is truncated hard and is only ever
    attached to an exception message.
    """
    try:
        body = response.json()
    except ValueError:
        return response.text[:200]
    if isinstance(body, dict) and isinstance(body.get("error"), dict):
        return str(body["error"].get("message", ""))[:200]
    return str(body)[:200]


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _as_decimal(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
