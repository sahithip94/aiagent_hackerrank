"""Public surface of the Stage 4B allocation layer.

Stage 4B owns exactly two output fields: ``allocations_json`` and
``unallocated_budget_usd``. Narrative fields belong to Stage 4C.
"""

from __future__ import annotations

from orchestrate.allocation.caps import cap_note, cap_selection
from orchestrate.allocation.case import (
    POLICY_BLOCK,
    POLICY_GREEDY,
    POLICY_OPTION_PLAN,
    POLICY_OPTION_PLAN_UNPARSED,
    build_allocation,
)
from orchestrate.allocation.models import (
    AdCapRow,
    Allocation,
    AllocationPlan,
    CapSelection,
    SkipRecord,
)
from orchestrate.allocation.options import (
    BookingOption,
    OptionComponent,
    OptionPlan,
    UnparsedOptionPlan,
    parse_option_plan,
)
from orchestrate.allocation.policy import (
    OptionChoice,
    block_allocate,
    choose_option,
    greedy_allocate,
    ineligibility_reason,
    rank_key,
)

__all__ = [
    "AdCapRow",
    "Allocation",
    "AllocationPlan",
    "BookingOption",
    "CapSelection",
    "OptionChoice",
    "OptionComponent",
    "OptionPlan",
    "POLICY_BLOCK",
    "POLICY_GREEDY",
    "POLICY_OPTION_PLAN",
    "POLICY_OPTION_PLAN_UNPARSED",
    "SkipRecord",
    "UnparsedOptionPlan",
    "block_allocate",
    "build_allocation",
    "cap_note",
    "cap_selection",
    "choose_option",
    "greedy_allocate",
    "ineligibility_reason",
    "parse_option_plan",
    "rank_key",
]
