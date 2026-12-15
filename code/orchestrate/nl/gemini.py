"""Gemini interpretation for the natural-language experiment.

Flow::

    user text -> Gemini (structured JSON) -> validator.py -> adapter -> 4A-4C

The model only converts English into the JSON described by
``request_schema.json``. It never allocates a budget, never sees campaign
performance records, and its output is never trusted: every response goes
through :func:`validator.validate_interpretation` before anything else happens.

The official Google Gen AI SDK (``google-genai``, imported as ``google.genai``)
is used. The API key comes from ``GEMINI_API_KEY`` and the model from
``GEMINI_MODEL``; neither is ever logged or stored in a result.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from orchestrate.data.store import DatasetStore

from orchestrate.nl.validator import ValidationResult, validate_interpretation

SCHEMA_PATH = Path(__file__).with_name("request_schema.json")
API_KEY_ENV = "GEMINI_API_KEY"
MODEL_ENV = "GEMINI_MODEL"
# Configurable default. Model availability can only be checked with the live
# service, so this name is a starting point, not a verified availability claim.
DEFAULT_MODEL = "gemini-2.5-flash"


class GeminiConfigError(RuntimeError):
    """The experiment is not configured (missing key, SDK or text)."""


@dataclass(frozen=True, slots=True)
class TokenUsage:
    """Token counts reported by the provider, when it reports them."""

    prompt_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None
    thoughts_tokens: int | None = None


@dataclass(frozen=True, slots=True)
class GeminiResult:
    """One interpretation attempt and its validation outcome.

    ``error`` is set for malformed JSON, provider failures, or a payload the
    validator rejected. ``validation`` is kept even when it failed so the
    caller can show the exact issues and the clarification question.
    """

    payload: Mapping | None
    validation: ValidationResult | None
    usage: TokenUsage | None
    error: str | None
    raw_text: str | None = None
    attempts: int = 1
    recoverable: bool = False

    @property
    def clarification(self) -> str | None:
        if self.validation is None:
            return None
        return self.validation.clarification_question


def load_schema(path: Path = SCHEMA_PATH) -> dict:
    """Load the request schema used to constrain the model.

    The file is UTF-8 with a BOM, so it is read as ``utf-8-sig``.
    """
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def api_key_from_env() -> str:
    """Return the Gemini key from the environment or fail clearly."""
    key = os.environ.get(API_KEY_ENV, "").strip()
    if not key:
        raise GeminiConfigError(
            f"{API_KEY_ENV} is not set; export it or put it in an ignored .env file"
        )
    return key


def model_from_env(default: str = DEFAULT_MODEL) -> str:
    """Return the configured model name, falling back to the default."""
    return os.environ.get(MODEL_ENV, "").strip() or default


def build_prompt(user_text: str) -> str:
    """The instruction sent to Gemini. No campaign records are included."""
    return (
        "Convert the marketing request below into the JSON object described "
        "by the response schema.\n"
        "Rules:\n"
        "- Use only campaign and case IDs that the request actually mentions; "
        "never invent an ID.\n"
        "- Never invent campaign performance, spend, counts or outcomes.\n"
        "- budget_usd must be a decimal string such as \"150\", never a number.\n"
        "- If required context is missing or instructions conflict, set "
        "clarification_required to true and ask exactly one question.\n"
        "- source_quotes must be exact excerpts from the request.\n"
        "- Do not decide allocations, caps or eligibility; the schema has no "
        "fields for them.\n"
        "\n"
        f"Request:\n{user_text}\n"
    )


def _build_config(schema: Mapping) -> dict:
    """Provider configuration: JSON output constrained by the schema."""
    return {
        "response_mime_type": "application/json",
        "response_json_schema": dict(schema),
        "temperature": 0,
    }


def _default_client():
    """Create the official SDK client from the environment.

    The key is checked first and the import is local, so mocked tests never
    need the SDK and a missing key fails before anything is loaded.
    """
    key = api_key_from_env()
    try:
        from google import genai
    except ImportError as error:  # pragma: no cover - installed here
        raise GeminiConfigError(
            "google-genai is not installed; install it in the experiment environment"
        ) from error
    return genai.Client(api_key=key)


def _usage(response) -> TokenUsage | None:
    metadata = getattr(response, "usage_metadata", None)
    if metadata is None:
        return None
    return TokenUsage(
        prompt_tokens=getattr(metadata, "prompt_token_count", None),
        output_tokens=getattr(metadata, "candidates_token_count", None),
        total_tokens=getattr(metadata, "total_token_count", None),
        thoughts_tokens=getattr(metadata, "thoughts_token_count", None),
    )


_RETRYABLE = (TimeoutError, ConnectionError)

_RECOVERABLE_MARKERS = (
    "503",
    "429",
    "UNAVAILABLE",
    "RESOURCE_EXHAUSTED",
    "DEADLINE_EXCEEDED",
    "OVERLOADED",
    "HIGH DEMAND",
    "TIMEOUT",
    "TEMPORARILY",
    "CONNECTION",
)


def is_recoverable_error(error: BaseException) -> bool:
    """Whether an unavailable/temporary Gemini failure can use the offline path."""
    if isinstance(error, _RETRYABLE):
        return True
    for attribute in ("code", "status_code"):
        if getattr(error, attribute, None) in (429, 503, "429", "503"):
            return True
    status = getattr(error, "status", None)
    if isinstance(status, str) and status.upper() in {
        "UNAVAILABLE",
        "RESOURCE_EXHAUSTED",
        "DEADLINE_EXCEEDED",
    }:
        return True
    message = str(error).upper()
    return any(marker in message for marker in _RECOVERABLE_MARKERS)


def interpret_request(
    user_text: str,
    *,
    store: DatasetStore,
    client=None,
    model: str | None = None,
    max_attempts: int = 1,
) -> GeminiResult:
    """Ask Gemini for a schema-shaped interpretation and validate it.

    The default is a single attempt. A caller may opt into retries with
    ``max_attempts``; only timeout/connection errors are retried, never a
    rejected interpretation, and there is no backoff loop here.
    """
    if not user_text.strip():
        raise GeminiConfigError("the user request is empty")
    if max_attempts < 1:
        raise ValueError("max_attempts must be at least 1")
    if client is None:
        client = _default_client()

    resolved_model = model or model_from_env()
    schema = load_schema()
    prompt = build_prompt(user_text)

    for attempt in range(1, max_attempts + 1):
        try:
            response = client.models.generate_content(
                model=resolved_model,
                contents=prompt,
                config=_build_config(schema),
            )
        except _RETRYABLE as error:
            if attempt == max_attempts:
                return GeminiResult(
                    payload=None,
                    validation=None,
                    usage=None,
                    error=f"{type(error).__name__}: {error}",
                    attempts=attempt,
                    recoverable=True,
                )
            continue
        except Exception as error:  # noqa: BLE001 - report provider failures safely
            return GeminiResult(
                payload=None,
                validation=None,
                usage=None,
                error=f"{type(error).__name__}: {error}",
                attempts=attempt,
                recoverable=is_recoverable_error(error),
            )

        usage = _usage(response)
        text = getattr(response, "text", None)
        if not text:
            return GeminiResult(
                payload=None,
                validation=None,
                usage=usage,
                error="Gemini returned an empty response",
                attempts=attempt,
                recoverable=True,
            )
        try:
            payload = json.loads(text)
        except json.JSONDecodeError as error:
            return GeminiResult(
                payload=None,
                validation=None,
                usage=usage,
                error=f"Gemini returned malformed JSON: {error}",
                raw_text=text,
                attempts=attempt,
                recoverable=True,
            )
        if not isinstance(payload, Mapping):
            return GeminiResult(
                payload=None,
                validation=None,
                usage=usage,
                error="Gemini returned JSON that is not an object",
                raw_text=text,
                attempts=attempt,
                recoverable=True,
            )

        validation = validate_interpretation(
            payload, store=store, source_text=user_text
        )
        if not validation.ok:
            reason = validation.clarification_question or "; ".join(
                issue.message for issue in validation.errors[:3]
            )
            return GeminiResult(
                payload=payload,
                validation=validation,
                usage=usage,
                error=f"interpretation rejected: {reason}",
                raw_text=text,
                attempts=attempt,
            )
        return GeminiResult(
            payload=payload,
            validation=validation,
            usage=usage,
            error=None,
            raw_text=text,
            attempts=attempt,
        )

    raise AssertionError("unreachable: the loop returns on the last attempt")
