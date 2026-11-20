"""The fake model client (M10).

Every automated test in the phase runs through this, with no API key and no
spend, which is the same arrangement the fake channel adapter gave Phase 1.
It lives in src/ rather than in tests/ for the same reason that one does: the
development composition root uses it when no key is configured, so it is
production code that happens to be fake rather than a test helper.

It can simulate everything the gateway's failure table names: transient and
permanent errors, a response that violates its schema, a response with no
usage object, and a response whose cost the provider declines to report.

Scripted responses are queued per task slot. A slot with nothing queued falls
back to synthesising a minimal object from the requested schema, which is what
lets a planner test exercise the whole flow without scripting every call.
"""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

from wiser.gateway.base import ModelError, ModelTransientError
from wiser.models import CostSource, ModelMessage, ModelResponse, ModelUsage

DEFAULT_TOKENS_IN = 800
DEFAULT_TOKENS_OUT = 400
DEFAULT_COST = Decimal("0.004")


class FakeModelClient:
    name = "fake"

    def __init__(self, *, cost_per_call: Decimal | None = DEFAULT_COST) -> None:
        self.calls: list[dict[str, Any]] = []
        self._scripts: dict[str, list[Any]] = {}
        self._cost = cost_per_call

        # Fault configuration, mirroring FakeChannelAdapter's shape so the
        # two fakes read the same way.
        self.fail_next: int = 0
        self.fail_forever: bool = False
        self.fail_with: type[Exception] = ModelTransientError
        self.violate_schema_next: int = 0
        self.omit_usage: bool = False
        self.omit_cost: bool = False
        self.closed: bool = False

    # -------------------------------------------------------- scripting

    def script(self, slot: str, payload: Any) -> None:
        """Queue one response for a task slot. Consumed in order."""
        self._scripts.setdefault(str(slot), []).append(payload)

    def calls_for(self, slot: str) -> list[dict[str, Any]]:
        return [call for call in self.calls if call["slot"] == str(slot)]

    @property
    def call_count(self) -> int:
        return len(self.calls)

    def reset(self) -> None:
        self.calls.clear()
        self.fail_next = 0
        self.fail_forever = False
        self.violate_schema_next = 0

    # ------------------------------------------------------------ client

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
        slot = schema_name
        self.calls.append(
            {
                "slot": slot,
                "model": model,
                "messages": [(m.role, m.content) for m in messages],
                "schema": schema,
            }
        )

        if self.fail_forever or self.fail_next > 0:
            if not self.fail_forever:
                self.fail_next -= 1
            raise self.fail_with(f"simulated {self.fail_with.__name__}")

        if self.violate_schema_next > 0:
            self.violate_schema_next -= 1
            text = json.dumps({"not": "the shape you asked for"})
        else:
            queued = self._scripts.get(slot)
            if queued:
                payload = queued.pop(0)
                text = payload if isinstance(payload, str) else json.dumps(payload)
            elif schema is not None:
                text = json.dumps(synthesise(schema))
            else:
                text = "a plausible completion"

        usage = ModelUsage()
        if not self.omit_usage:
            cost = None if self.omit_cost else self._cost
            usage = ModelUsage(
                tokens_in=DEFAULT_TOKENS_IN,
                tokens_out=DEFAULT_TOKENS_OUT,
                cost_usd=cost,
                cost_source=CostSource.PROVIDER if cost is not None else CostSource.UNKNOWN,
            )
        return ModelResponse(text=text, model=model, usage=usage)

    async def close(self) -> None:
        self.closed = True


def synthesise(schema: dict[str, Any], *, root: dict[str, Any] | None = None) -> Any:
    """A minimal value satisfying a JSON schema.

    Only the subset the Phase 2 schemas use is handled, which is deliberate:
    a general implementation would be a second schema library, and a schema
    this cannot build is a schema a test should be scripting explicitly.
    """
    root = root or schema
    if "$ref" in schema:
        name = schema["$ref"].rsplit("/", 1)[-1]
        return synthesise(root.get("$defs", {})[name], root=root)
    if "enum" in schema:
        return schema["enum"][0]
    if "anyOf" in schema:
        options = [option for option in schema["anyOf"] if option.get("type") != "null"]
        return synthesise(options[0] if options else schema["anyOf"][0], root=root)

    kind = schema.get("type")
    if kind == "object":
        return {
            name: synthesise(definition, root=root)
            for name, definition in schema.get("properties", {}).items()
        }
    if kind == "array":
        count = max(int(schema.get("minItems", 1)), 1)
        return [synthesise(schema.get("items", {}), root=root) for _ in range(count)]
    if kind == "integer":
        return int(schema.get("minimum", 1))
    if kind == "number":
        return float(schema.get("minimum", 1))
    if kind == "boolean":
        return False
    if kind == "null":
        return None
    minimum = int(schema.get("minLength", 0))
    return "sample" if minimum <= 6 else "s" * minimum


class ExplodingModelClient:
    """Fails every call. Used where a test must prove nothing was dispatched."""

    name = "exploding"

    def __init__(self) -> None:
        self.calls = 0

    async def complete(self, **kwargs: Any) -> ModelResponse:
        self.calls += 1
        raise ModelError("this client must never be called")

    async def close(self) -> None:
        return None
