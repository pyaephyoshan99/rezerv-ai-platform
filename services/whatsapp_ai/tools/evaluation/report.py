"""Prints an evaluation run, saves it as JSON and compares it with an earlier run."""

import json
from pathlib import Path
from typing import Any

from services.whatsapp_ai.tools.evaluation.scoring import CaseOutcome

# Headline numbers shown in the summary and the comparison, with how to read them.
HEADLINES = [
    ("intent_accuracy", "Intent accuracy", "higher is better"),
    ("language_accuracy", "Language accuracy", "higher is better"),
    ("sentiment_accuracy", "Sentiment accuracy", "higher is better"),
    ("details_accuracy", "Details accuracy", "higher is better"),
    ("staff_handoff_recall", "Staff handoff recall", "must be 1.0"),
    ("missed_staff_handoffs", "Missed staff handoffs", "must be 0"),
    ("needless_staff_handoffs", "Needless staff handoffs", "lower is better"),
    ("llm_failures", "LLM failures", "lower is better"),
    ("latency_ms_p50", "Latency p50 (ms)", ""),
    ("latency_ms_p95", "Latency p95 (ms)", ""),
    ("cost_usd", "Cost of the run (USD)", ""),
]


def outcome_record(outcome: CaseOutcome) -> dict[str, Any]:
    """Return one case's result as it is saved in the JSON report."""
    case = outcome.case
    return {
        "text": case.text,
        "expected_intent": case.intent.value if case.intent else None,
        "expected_also": [intent.value for intent in case.also],
        "intent": outcome.intent,
        "intents": list(outcome.intents),
        "expected_language": case.language,
        "language": outcome.language,
        "expected_sentiment": case.sentiment.value if case.sentiment else None,
        "sentiment": outcome.sentiment,
        "expected_details": dict(case.details),
        "details": outcome.details if case.details else None,
        "must_reach_staff": case.must_reach_staff,
        "reached_staff": outcome.reached_staff,
        "failure": outcome.failure,
        "latency_ms": outcome.latency_ms,
        "correct": outcome.intent_correct
        and outcome.language_correct
        and outcome.sentiment_correct
        and outcome.details_correct
        and not outcome.missed_staff_handoff
        and not outcome.needless_staff_handoff,
    }


def save_report(
    path: Path, run: dict[str, Any], summary: dict[str, Any], outcomes: list[CaseOutcome]
) -> None:
    """Write the run settings, the summary and every case result as one JSON file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    report = {
        "run": run,
        "summary": summary,
        "outcomes": [outcome_record(outcome) for outcome in outcomes],
    }
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")


def format_summary(run: dict[str, Any], summary: dict[str, Any]) -> str:
    """Return the headline numbers and the per-intent and per-language tables."""
    lines = [
        f"Model {run['model']}  effort {run['effort'] or 'default'}  prompt {run['prompt']}",
        f"{summary['cases']} cases",
        "",
    ]
    lines += [f"  {label:<26}{_show(summary[key]):>10}   {hint}" for key, label, hint in HEADLINES]
    for title, table in (
        ("By intent", summary["by_intent"]),
        ("By language", summary["by_language"]),
    ):
        lines += ["", title]
        lines += [
            f"  {group:<22}{row['correct']:>4}/{row['cases']:<4}"
            f"{'' if row['correct'] == row['cases'] else '  <-'}"
            for group, row in table.items()
        ]
    return "\n".join(lines)


def format_mistakes(outcomes: list[CaseOutcome]) -> str:
    """Return every wrong case, unsafe ones (missed staff handoffs) first."""
    records = [outcome_record(outcome) for outcome in outcomes]
    wrong = [record for record in records if not record["correct"]]
    if not wrong:
        return "No mistakes."
    wrong.sort(key=lambda record: not (record["must_reach_staff"] and not record["reached_staff"]))
    lines = ["Mistakes (missed staff handoffs first)"]
    for record in wrong:
        lines.append(f"  {record['text']}")
        lines.append(
            f"    intent {_expected(record)} -> {', '.join(record['intents']) or record['intent']}"
            f"   language {record['expected_language']} -> {record['language']}"
            + (
                f"   sentiment {record['expected_sentiment']} -> {record['sentiment']}"
                if record["expected_sentiment"]
                else ""
            )
            + (
                f"   details {record['expected_details']} -> {record['details']}"
                if record["expected_details"]
                else ""
            )
            + f"   staff {record['must_reach_staff']} -> {record['reached_staff']}"
            + (f"   failure {record['failure']}" if record["failure"] else "")
        )
    return "\n".join(lines)


def format_comparison(previous: dict[str, Any], current: dict[str, Any]) -> str:
    """Return the headline numbers side by side and the cases whose result changed."""
    lines = [
        f"Compared with {previous['run']['started_at']} "
        f"({previous['run']['model']}, prompt {previous['run']['prompt']})",
        f"  {'':<26}{'before':>10}{'now':>10}",
    ]
    before_summary, now_summary = previous["summary"], current["summary"]
    lines += [
        f"  {label:<26}{_show(before_summary.get(key)):>10}{_show(now_summary[key]):>10}"
        for key, label, _ in HEADLINES
    ]
    was_correct = {record["text"]: record["correct"] for record in previous["outcomes"]}
    now = current["outcomes"]
    fixed = [r["text"] for r in now if r["correct"] and was_correct.get(r["text"]) is False]
    broken = [r["text"] for r in now if not r["correct"] and was_correct.get(r["text"])]
    lines += ["", f"Now wrong ({len(broken)})", *[f"  {text}" for text in broken]]
    lines += ["", f"Now right ({len(fixed)})", *[f"  {text}" for text in fixed]]
    return "\n".join(lines)


def _show(value: Any) -> str:
    """Return a number for the tables; '-' when there is none."""
    return "-" if value is None else str(value)


def _expected(record: dict[str, Any]) -> str:
    """Return the expected intent, followed by any other expected intents."""
    return ", ".join([str(record["expected_intent"]), *record["expected_also"]])
