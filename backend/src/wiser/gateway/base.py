"""The model gateway interface.

M3 requires that no OpenRouter type crosses this boundary. The planner and
the researcher import this module and the neutral types in wiser.models, and
only a composition root ever constructs the concrete client. That is the same
arrangement M13 uses for the channel vendor, and an import-linter contract
enforces it the same way.

The split inside this package follows the one the sender and the channel
adapter already use: the client does one HTTP round trip and maps status codes
to the taxonomy below, and the policy that sits on top of it, retries, the
re-ask, the ceiling and the accounting, lives in service.py. Retrying inside
an adapter would hide the attempt count from the thing that has to bound it.
"""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

from wiser.models import ModelMessage, ModelResponse


class ModelError(Exception):
    """Any gateway failure."""


class ModelTransientError(ModelError):
    """Worth retrying: 429, a 5XX, a timeout, a connection failure."""


class ModelAuthError(ModelError):
    """The credential is wrong or revoked. Retrying cannot help."""


class ModelConfigError(ModelError):
    """A malformed request or a model this account cannot reach.

    Separate from ModelAuthError because the operator action differs: one is
    a new key, the other is a corrected model identifier. ADR 0008 requires a
    typo in configuration to be obvious within one run, and the error class
    is how it says so.
    """


class ModelSchemaError(ModelError):
    """The response violated its schema, and the re-ask budget is spent.

    No partially parsed object ever reaches the caller: MG-AC-11 asserts it,
    and the gateway raises this instead of returning what it managed to read.
    """


class SpendCeilingError(ModelError):
    """M6. The budget scope has reached its ceiling, refused before dispatch.

    Carries the numbers because the caller has to tell the user what was
    reached, and the planner has to decide what to do about it. The gateway
    never truncates, downgrades or substitutes a cheaper model; that decision
    is not the gateway's to take.
    """

    def __init__(self, budget_scope: str, spend_usd, ceiling_usd) -> None:
        super().__init__(
            f"budget scope {budget_scope} has spent {spend_usd} of its {ceiling_usd} ceiling"
        )
        self.budget_scope = budget_scope
        self.spend_usd = spend_usd
        self.ceiling_usd = ceiling_usd


@runtime_checkable
class ModelClient(Protocol):
    """One completion, one round trip. No retries, no accounting, no policy."""

    name: str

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
        """Returns the completion. Raises a ModelError subclass on failure."""
        ...

    async def close(self) -> None: ...


def strict_schema(model: type) -> dict[str, Any]:
    """A Pydantic model as a strict JSON schema.

    OpenRouter passes structured output requests through to the provider, and
    the strict form requires every object to forbid additional properties and
    to list every property as required. Pydantic emits neither by default, so
    the schema is tightened here rather than at each call site.

    ADR 0008 notes that this is where Pydantic meets a codebase that uses
    stdlib dataclasses everywhere else. The boundary is deliberate and narrow:
    Pydantic describes what a model must return, and the result is converted
    into dataclasses or plain dicts before it travels any further.
    """
    schema = model.model_json_schema()
    _tighten(schema)
    return schema


def _tighten(node: Any) -> None:
    if isinstance(node, dict):
        if node.get("type") == "object" and "properties" in node:
            node["additionalProperties"] = False
            node["required"] = list(node["properties"].keys())
            # Every property is required, so a Pydantic default is only for
            # parsing older scripted replies. Strict providers reject the
            # keyword, so it never reaches the request.
            for definition in node["properties"].values():
                if isinstance(definition, dict):
                    definition.pop("default", None)
        for value in node.values():
            _tighten(value)
    elif isinstance(node, list):
        for item in node:
            _tighten(item)
