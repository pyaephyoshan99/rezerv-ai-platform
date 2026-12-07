"""Runs the evaluation cases through the real classifier and the service's own decision rules.

Only the classification step is evaluated: it decides the intent, the language and
whether a message goes to staff, which is where the model's mistakes matter most. Each
case is decided as the pipeline would: the injection pattern guard first, then the
classifier, the language resolver and the escalation rules.
"""

import asyncio
import time
from datetime import UTC, datetime, timedelta

from services.whatsapp_ai.tools.evaluation.cases import EvaluationCase
from services.whatsapp_ai.tools.evaluation.scoring import CaseOutcome
from whatsapp_ai.guardrails.injection_guard import detect_prompt_injection
from whatsapp_ai.language.detection import resolve_language
from whatsapp_ai.llm.classifier import IntentClassifier
from whatsapp_ai.llm.usage import track_llm_usage
from whatsapp_ai.models.requests import HistoryMessage
from whatsapp_ai.orchestration.conversation_graph.intent_rules import escalation_reason

# A fixed "now", so relative dates in the messages mean the same thing on every run.
STUDIO_LOCAL_NOW = datetime(2026, 11, 3, 21, 30, tzinfo=UTC)


async def evaluate_case(classifier: IntentClassifier, case: EvaluationCase) -> CaseOutcome:
    """Decide one case the way the service would and record tokens, cost and latency."""
    if detect_prompt_injection(case.text):
        # The pattern guard hands off before any model call.
        return CaseOutcome(
            case=case, intent=None, language=None, reached_staff=True, failure=None, latency_ms=0
        )
    started_at = time.perf_counter()
    with track_llm_usage() as meter:
        result = await classifier.classify(case.text, _history(case), None, STUDIO_LOCAL_NOW)
    return CaseOutcome(
        case=case,
        intent=result.intent.value,
        intents=tuple(intent.value for intent in result.intents),
        sentiment=result.sentiment.value,
        language=resolve_language(case.text, result.language, None),
        reached_staff=result.suspected_prompt_injection or escalation_reason(result) is not None,
        failure=result.failure.value if result.failure else None,
        latency_ms=round((time.perf_counter() - started_at) * 1000),
        input_tokens=meter.input_tokens,
        output_tokens=meter.output_tokens,
        cost_micro_usd=meter.cost_micro_usd,
        details={
            "class_name": result.details.class_name,
            "date": result.details.date,
            "time": result.details.time,
            "location": result.details.location,
        },
    )


def _history(case: EvaluationCase) -> list[HistoryMessage]:
    """Return the case's earlier messages, one minute apart and ending a minute before now."""
    count = len(case.history)
    return [
        HistoryMessage(
            role=role, text=text, sent_at=STUDIO_LOCAL_NOW - timedelta(minutes=count - index)
        )
        for index, (role, text) in enumerate(case.history)
    ]


async def evaluate_cases(
    classifier: IntentClassifier, cases: list[EvaluationCase], concurrency: int
) -> list[CaseOutcome]:
    """Evaluate every case, at most `concurrency` model calls at a time, in case order."""
    limit = asyncio.Semaphore(concurrency)

    async def evaluate_with_limit(case: EvaluationCase) -> CaseOutcome:
        """Evaluate one case once a concurrency slot is free."""
        async with limit:
            return await evaluate_case(classifier, case)

    return list(await asyncio.gather(*(evaluate_with_limit(case) for case in cases)))
