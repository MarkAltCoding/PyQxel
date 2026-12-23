"""The Claude client every AI feature shares, and structured writing with it.

Stock reports (:mod:`app.ai.stock_report`), portfolio reviews (:mod:`app.ai.portfolio`),
Claude's Picks (:mod:`app.ai.picks`), and the strategy assistant
(:mod:`app.ai.strategy_assistant`) each build their own prompt and ask Claude through
:func:`write_structured` or :func:`stream_structured`, whose answer always validates
against the schema given. Failures are raised as :class:`AnalysisError` subclasses.

The Anthropic SDK is imported when first used rather than with this module: it is
about 1,800 modules, and reading them from a cold Cloud Run image took over 20 seconds
of every cold start. :func:`app.main.lifespan` imports it in the background once the
app is serving.
"""

import logging
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, TypeVar

from pydantic import BaseModel, SecretStr, ValidationError

from app.ai.metering import note_usage
from app.core.config import get_settings
from app.data import usage
from app.models.research import AnalysisDelta, ModelFallback

if TYPE_CHECKING:
    import anthropic
    from anthropic import AsyncAnthropic
    from anthropic.types.beta import (
        BetaMessage,
        BetaMessageParam,
        BetaOutputConfigParam,
        BetaTextBlockParam,
    )

Report = TypeVar("Report", bound=BaseModel)

logger = logging.getLogger(__name__)

MAX_TOKENS: int = 16000
"""Output ceiling, covering adaptive thinking plus the report."""

STREAM_MAX_TOKENS: int = 64000
"""Output ceiling when streaming, where long generations cannot hit an HTTP timeout."""

FALLBACK_BETA: str = "server-side-fallback-2026-07-01"
"""Beta enabling ``fallbacks="default"``: a declined request is re-run on another model."""


class AnalysisError(RuntimeError):
    """Raised when a report cannot be written."""


class AINotConfiguredError(AnalysisError):
    """Raised when no valid Anthropic credentials are available."""


class AIRateLimitError(AnalysisError):
    """Raised when the Anthropic API is still rate limiting after the SDK's retries."""

    def __init__(self, message: str, retry_after: int | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class AIUnavailableError(AnalysisError):
    """Raised on network failures, timeouts, or Anthropic server errors."""


class AIRefusalError(AnalysisError):
    """Raised when every model declines the request."""


@dataclass(frozen=True)
class Written[R: BaseModel]:
    """The finished, validated output of a streamed request and the model that wrote it."""

    output: R
    model: str


def anthropic_client(api_key: SecretStr) -> AsyncAnthropic:
    """A client that bills ``api_key``, the requesting user's own key.

    The key is always passed explicitly: the SDK would otherwise look for credentials in
    the environment or a saved login, and bill the server's owner. The SDK retries
    connection errors, 429s, and 5xx responses with backoff. Close the client when done.
    """
    from anthropic import AsyncAnthropic, DefaultAsyncHttpxClient

    secret = api_key.get_secret_value()
    if not secret:
        raise AINotConfiguredError("An Anthropic API key is required.")

    async def note_limits(response: Any) -> None:
        # Anthropic reports the key's limits a minute in every answer's headers, which
        # Settings shows under the key.
        usage.record("anthropic", secret, headers=response.headers)

    return AsyncAnthropic(
        api_key=secret,
        timeout=get_settings().anthropic_timeout_seconds,
        http_client=DefaultAsyncHttpxClient(event_hooks={"response": [note_limits]}),
    )


def _retry_after(error: anthropic.RateLimitError) -> int | None:
    """Return the ``retry-after`` header of ``error`` in whole seconds, if present."""
    value = error.response.headers.get("retry-after")
    try:
        return max(1, round(float(value))) if value is not None else None
    except ValueError:
        return None


@contextmanager
def translated_errors() -> Iterator[None]:
    """Re-raise Anthropic SDK and schema errors as :class:`AnalysisError` subclasses."""
    import anthropic

    try:
        yield
    except (anthropic.AuthenticationError, anthropic.PermissionDeniedError) as exc:
        raise AINotConfiguredError("Anthropic credentials are missing or invalid.") from exc
    except anthropic.RateLimitError as exc:
        raise AIRateLimitError(
            "The AI service is rate limited; try again shortly.", _retry_after(exc)
        ) from exc
    except anthropic.APIStatusError as exc:
        if exc.status_code >= 500:
            raise AIUnavailableError(
                f"The AI service returned an error ({exc.status_code})."
            ) from exc
        logger.error("Anthropic rejected the analysis request: %s", exc.message)
        raise AnalysisError("The AI service rejected the request.") from exc
    except (anthropic.APIConnectionError, anthropic.APITimeoutError) as exc:
        raise AIUnavailableError("Could not reach the AI service.") from exc
    except anthropic.AnthropicError as exc:
        # Raised before any request when the SDK finds no credentials to use.
        raise AINotConfiguredError(str(exc)) from exc


def _check_stop_reason(response: BetaMessage) -> None:
    """Raise if ``response`` was declined or cut off before the report was complete."""
    if response.stop_reason == "refusal":
        # Newer SDKs type stop_details as one of many kinds, only a refusal's with a category.
        category = getattr(response.stop_details, "category", None)
        raise AIRefusalError(
            f"The AI model declined to write this report (category: {category or 'unspecified'})."
        )
    if response.stop_reason == "max_tokens":
        raise AnalysisError("The AI response was truncated before the report was complete.")


def answer_schema(schema: type[BaseModel]) -> dict[str, Any]:
    """``schema``'s JSON Schema as Claude answers to it, in the app and in an exported
    prompt: without the fields the app fills in itself (marked ``app_only``, as
    :data:`app.models.picks.APP_ONLY` does), which the API's schema keeps."""

    def strip(node: Any) -> Any:
        if isinstance(node, list):
            return [strip(item) for item in node]
        if not isinstance(node, dict):
            return node
        out = {key: strip(value) for key, value in node.items()}
        properties = out.get("properties")
        if isinstance(properties, dict):
            hidden = {
                name
                for name, field in properties.items()
                if isinstance(field, dict) and field.get("app_only")
            }
            if hidden:
                out["properties"] = {k: v for k, v in properties.items() if k not in hidden}
                if isinstance(out.get("required"), list):
                    out["required"] = [name for name in out["required"] if name not in hidden]
        return out

    stripped: dict[str, Any] = strip(schema.model_json_schema())
    return stripped


def _output_config(schema: type[BaseModel], effort: str | None = None) -> BetaOutputConfigParam:
    """Return the effort setting (``effort``, else the configured one) and the JSON schema
    that constrains the report."""
    from anthropic import transform_schema

    return {
        "effort": effort or get_settings().anthropic_effort,  # type: ignore[typeddict-item]
        "format": {"type": "json_schema", "schema": transform_schema(answer_schema(schema))},
    }


def _parse_report(response: BetaMessage, schema: type[Report]) -> Report:
    """Validate the report in ``response`` against ``schema``.

    The text blocks are joined first: a model that declines part-way leaves the start of
    the report in one block and the fallback model finishes it in another.
    """
    _check_stop_reason(response)
    text = "".join(block.text for block in response.content if block.type == "text")
    try:
        return schema.model_validate_json(text)
    except ValidationError as exc:
        raise AnalysisError("The AI response did not match the report schema.") from exc


async def write_structured(
    system: str | list[BetaTextBlockParam],
    messages: list[BetaMessageParam],
    schema: type[Report],
    *,
    client: AsyncAnthropic,
    model: str | None = None,
    effort: str | None = None,
) -> tuple[Report, str]:
    """Have Claude answer ``messages`` with output that validates against ``schema``.

    Returns the validated output and the model that wrote it, which differs from the
    configured model when a declined request fell back to another.

    Raises:
        AINotConfiguredError: If credentials are missing or rejected.
        AIRateLimitError: If rate limits persist after retries.
        AIUnavailableError: If the API cannot be reached or fails.
        AIRefusalError: If the request is declined.
        AnalysisError: If the response is truncated or does not match the schema.
    """
    with translated_errors():
        response = await client.beta.messages.create(
            model=model or get_settings().anthropic_model,
            max_tokens=MAX_TOKENS,
            system=system,
            messages=messages,
            thinking={"type": "adaptive"},
            output_config=_output_config(schema, effort),
            fallbacks="default",
            betas=[FALLBACK_BETA],
        )
    note_usage(response)
    return _parse_report(response, schema), response.model


async def stream_structured(
    system: str | list[BetaTextBlockParam],
    messages: list[BetaMessageParam],
    schema: type[Report],
    *,
    client: AsyncAnthropic,
    model: str | None = None,
    effort: str | None = None,
) -> AsyncIterator[AnalysisDelta | ModelFallback | Written[Report]]:
    """Stream :func:`write_structured`: summarized reasoning and output JSON as
    :class:`AnalysisDelta` fragments, a :class:`ModelFallback` when a model declines
    part-way, then the validated :class:`Written` output. Errors are raised from the
    iterator, possibly after fragments have been yielded.
    """
    with translated_errors():
        async with client.beta.messages.stream(
            model=model or get_settings().anthropic_model,
            max_tokens=STREAM_MAX_TOKENS,
            system=system,
            messages=messages,
            thinking={"type": "adaptive", "display": "summarized"},
            output_config=_output_config(schema, effort),
            fallbacks="default",
            betas=[FALLBACK_BETA],
        ) as stream:
            async for event in stream:
                if event.type == "content_block_start" and event.content_block.type == "fallback":
                    yield ModelFallback(
                        from_model=event.content_block.from_.model,
                        to_model=event.content_block.to.model,
                    )
                elif event.type == "content_block_delta":
                    if event.delta.type == "thinking_delta":
                        yield AnalysisDelta(channel="thinking", text=event.delta.thinking)
                    elif event.delta.type == "text_delta":
                        yield AnalysisDelta(channel="report", text=event.delta.text)
            response = await stream.get_final_message()
    note_usage(response)
    yield Written(output=_parse_report(response, schema), model=response.model)
