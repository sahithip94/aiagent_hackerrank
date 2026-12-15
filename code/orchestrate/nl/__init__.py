"""Natural-language layer for the Orchestrate campaign assistant.

It turns a conversational request into a validated structured request, adapts
the selected case for the deterministic engine, and presents the engine's
decision in plain language.

Gemini may interpret and explain. It never calculates metrics, allocates budget
or overrides a guardrail: every model response is validated against the
records before use, and a deterministic path remains available when it is not.

Modules
-------
``discovery``    campaign/market/case discovery from free text
``gemini``       schema-constrained interpretation and usage reporting
``validator``    independent validation of an interpretation
``adapter``      temporary case bundle for explicit restrictions
``conversation`` multi-turn state and message routing
``references``   human-readable references for internal IDs
``copywriter``   grounded creative copy generation
``explainer``    fact sheet, deterministic and Gemini explanations
``presenter``    conversational response rendering
``offline``      interpretation without a model call
``service``      orchestration used by ``main.py``
"""

from orchestrate.nl.conversation import ConversationState
from orchestrate.nl.discovery import DiscoveryResult, discover_context
from orchestrate.nl.gemini import (
    GeminiConfigError,
    GeminiResult,
    TokenUsage,
    interpret_request,
)
from orchestrate.nl.offline import OFFLINE_NOTICE, offline_interpretation
from orchestrate.nl.service import (
    TurnResult,
    build_conversation_state,
    converse_turn,
    present_state,
    run_conversation,
    run_interactive,
    run_structured,
)
from orchestrate.nl.validator import (
    NormalizedRequest,
    ValidationIssue,
    ValidationResult,
    validate_interpretation,
)

__all__ = [
    "ConversationState",
    "DiscoveryResult",
    "GeminiConfigError",
    "GeminiResult",
    "NormalizedRequest",
    "OFFLINE_NOTICE",
    "TokenUsage",
    "TurnResult",
    "ValidationIssue",
    "ValidationResult",
    "build_conversation_state",
    "converse_turn",
    "discover_context",
    "interpret_request",
    "offline_interpretation",
    "present_state",
    "run_conversation",
    "run_interactive",
    "run_structured",
    "validate_interpretation",
]
