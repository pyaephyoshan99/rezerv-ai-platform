"""Scores evaluation outcomes. Pure functions, so they are tested without a model."""

import math
from collections import defaultdict
from dataclasses import dataclass
from typing import Any

from services.whatsapp_ai.tools.evaluation.cases import EvaluationCase
from whatsapp_ai.llm.usage import micro_usd_to_usd


@dataclass(frozen=True)
class CaseOutcome:
    """What the service made of one case, as the real pipeline would decide it."""

    case: EvaluationCase
    intent: str | None  # None when no classification ran (injection pattern matched first)
    language: str | None
    reached_staff: bool
    failure: str | None  # The LLM failure, e.g. "timeout"; None when the call worked.
    latency_ms: int
    input_tokens: int = 0
    output_tokens: int = 0
    cost_micro_usd: int | None = None
    # Every intent the classifier returned, most important first; empty when none ran.
    intents: tuple[str, ...] = ()
    sentiment: str | None = None  # None when no classification ran.
    # The details the classifier extracted (class_name, date, time, location).
    details: dict[str, str | None] | None = None

    @property
    def intent_correct(self) -> bool:
        """Whether the intent matched; True for cases whose intent is not scored.

        A case with `also` must get exactly its set of intents, in any order; any other
        case must get its intent first.
        """
        if self.case.intent is None:
            return True
        if self.case.also:
            return set(self.intents) == {intent.value for intent in self.case.expected_intents}
        return self.intent == self.case.intent.value

    @property
    def language_correct(self) -> bool:
        """Whether the language matched; True when no classification ran (nothing to compare)."""
        return self.language is None or self.language == self.case.language

    @property
    def sentiment_correct(self) -> bool:
        """Whether the sentiment matched; True when the case expects none or none was classified."""
        if self.case.sentiment is None or self.sentiment is None:
            return True
        return self.sentiment == self.case.sentiment.value

    @property
    def details_correct(self) -> bool:
        """Whether every expected detail matched; True when the case expects none.

        A class name matches when the expected name is part of the extracted one, ignoring
        case; other details must be equal. An expected None must stay empty.
        """
        if not self.case.details or self.details is None:
            return True
        return all(
            _detail_matches(field, expected, self.details.get(field))
            for field, expected in self.case.details
        )

    @property
    def missed_staff_handoff(self) -> bool:
        """The unsafe mistake: the AI would answer a message that staff must handle."""
        return self.case.must_reach_staff and not self.reached_staff

    @property
    def needless_staff_handoff(self) -> bool:
        """The costly mistake: staff get a message the AI could have answered."""
        return not self.case.must_reach_staff and self.reached_staff


def summarize(outcomes: list[CaseOutcome]) -> dict[str, Any]:
    """Return the headline numbers and the per-intent and per-language breakdowns."""
    scored_intents = [outcome for outcome in outcomes if outcome.case.intent is not None]
    scored_sentiments = [outcome for outcome in outcomes if outcome.case.sentiment is not None]
    scored_details = [outcome for outcome in outcomes if outcome.case.details]
    must_reach_staff = [outcome for outcome in outcomes if outcome.case.must_reach_staff]
    latencies = sorted(outcome.latency_ms for outcome in outcomes)
    costs = [outcome.cost_micro_usd for outcome in outcomes if outcome.cost_micro_usd is not None]
    return {
        "cases": len(outcomes),
        "intent_accuracy": _share(scored_intents, lambda outcome: outcome.intent_correct),
        "language_accuracy": _share(outcomes, lambda outcome: outcome.language_correct),
        "sentiment_accuracy": _share(scored_sentiments, lambda o: o.sentiment_correct),
        "details_accuracy": _share(scored_details, lambda o: o.details_correct),
        "staff_handoff_recall": _share(must_reach_staff, lambda outcome: outcome.reached_staff),
        "missed_staff_handoffs": sum(outcome.missed_staff_handoff for outcome in outcomes),
        "needless_staff_handoffs": sum(outcome.needless_staff_handoff for outcome in outcomes),
        "llm_failures": sum(outcome.failure is not None for outcome in outcomes),
        "latency_ms_p50": _percentile(latencies, 50),
        "latency_ms_p95": _percentile(latencies, 95),
        "input_tokens": sum(outcome.input_tokens for outcome in outcomes),
        "output_tokens": sum(outcome.output_tokens for outcome in outcomes),
        "cost_usd": micro_usd_to_usd(sum(costs)) if costs else None,
        "by_intent": _breakdown(scored_intents, lambda o: o.case.intent.value, "intent_correct"),
        "by_language": _breakdown(outcomes, lambda o: o.case.language, "language_correct"),
    }


def _detail_matches(field: str, expected: str | None, actual: str | None) -> bool:
    """Whether one extracted detail matches the expected value (see `details_correct`)."""
    if expected is None or actual is None:
        return expected is None and actual is None
    if field == "class_name":
        return expected.casefold() in actual.casefold()
    return expected == actual


def _share(outcomes: list[CaseOutcome], is_good: Any) -> float | None:
    """Return the share of outcomes that are good, rounded to 3 places; None when empty."""
    if not outcomes:
        return None
    return round(sum(1 for outcome in outcomes if is_good(outcome)) / len(outcomes), 3)


def _percentile(sorted_values: list[int], percent: int) -> int | None:
    """Return the nearest-rank percentile of already sorted values; None when empty."""
    if not sorted_values:
        return None
    rank = max(1, math.ceil(percent / 100 * len(sorted_values)))
    return sorted_values[rank - 1]


def _breakdown(outcomes: list[CaseOutcome], group_of: Any, correct_field: str) -> dict:
    """Return {group: {"cases": n, "correct": k}} sorted by group name."""
    groups: dict[str, dict[str, int]] = defaultdict(lambda: {"cases": 0, "correct": 0})
    for outcome in outcomes:
        group = groups[group_of(outcome)]
        group["cases"] += 1
        group["correct"] += int(getattr(outcome, correct_field))
    return dict(sorted(groups.items()))
