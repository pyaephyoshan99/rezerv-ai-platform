r"""Measures how well the configured model classifies the evaluation cases.

    uv run python -m services.whatsapp_ai.tools.evaluation
    uv run python -m services.whatsapp_ai.tools.evaluation \
        --compare services/whatsapp_ai/eval-results/<earlier run>.json

Uses the LLM settings from services/whatsapp_ai/.env (LLM_MODEL, LLM_API_KEY, LLM_EFFORT,
prices) and makes one model call per case, so a run costs real tokens. Run it before and
after every prompt or model change and compare. Every run is saved under
services/whatsapp_ai/eval-results/ (not committed).

Exit code: 0 when good enough, 1 when a message that staff must handle would be answered
by the AI or intent accuracy is below --min-intent-accuracy, 2 when the LLM is not set.
"""

import argparse
import asyncio
import json
import sys
from contextlib import AsyncExitStack
from datetime import UTC, datetime
from pathlib import Path

from services.whatsapp_ai.tools.evaluation.cases import CASES_FILE, load_cases
from services.whatsapp_ai.tools.evaluation.report import (
    format_comparison,
    format_mistakes,
    format_summary,
    save_report,
)
from services.whatsapp_ai.tools.evaluation.runner import evaluate_cases
from services.whatsapp_ai.tools.evaluation.scoring import summarize
from whatsapp_ai.config import load_settings
from whatsapp_ai.dependencies import build_llm_client
from whatsapp_ai.llm.classifier import IntentClassifier
from whatsapp_ai.llm.prompt_templates import CLASSIFICATION_PROMPT

# Reports stay with this service, whichever folder the command runs from.
RESULTS_DIRECTORY = Path(__file__).resolve().parents[2] / "eval-results"


def parse_arguments() -> argparse.Namespace:
    """Read the command-line options."""
    parser = argparse.ArgumentParser(
        prog="python -m services.whatsapp_ai.tools.evaluation", description=__doc__
    )
    parser.add_argument("--cases", type=Path, default=CASES_FILE, help="cases YAML file")
    parser.add_argument("--compare", type=Path, help="an earlier report to compare with")
    parser.add_argument("--concurrency", type=int, default=4, help="model calls at a time")
    parser.add_argument(
        "--min-intent-accuracy", type=float, default=0.0, help="fail below this (0 to 1)"
    )
    return parser.parse_args()


async def main() -> int:
    """Run the evaluation, print and save the report; return the exit code."""
    arguments = parse_arguments()
    settings = load_settings()
    cases = load_cases(arguments.cases)
    started_at = datetime.now(UTC)
    async with AsyncExitStack() as resources:
        llm_client = build_llm_client(settings, resources)
        if llm_client is None:
            print(
                "The LLM is not configured: set LLM_MODEL and LLM_API_KEY in "
                "services/whatsapp_ai/.env."
            )
            return 2
        outcomes = await evaluate_cases(
            IntentClassifier(llm_client), cases, max(1, arguments.concurrency)
        )

    run = {
        "started_at": started_at.isoformat(timespec="seconds"),
        "model": settings.llm_model,
        "effort": settings.llm_effort,
        "prompt": CLASSIFICATION_PROMPT,
        "cases_file": str(arguments.cases),
    }
    summary = summarize(outcomes)
    report_path = RESULTS_DIRECTORY / f"{started_at:%Y%m%d-%H%M%S}-{settings.llm_model}.json"
    save_report(report_path, run, summary, outcomes)

    print(format_summary(run, summary))
    print()
    print(format_mistakes(outcomes))
    if arguments.compare:
        current = json.loads(report_path.read_text(encoding="utf-8"))
        previous = json.loads(arguments.compare.read_text(encoding="utf-8"))
        print()
        print(format_comparison(previous, current))
    print(f"\nSaved {report_path}")

    accurate_enough = (summary["intent_accuracy"] or 0) >= arguments.min_intent_accuracy
    return 0 if summary["missed_staff_handoffs"] == 0 and accurate_enough else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
