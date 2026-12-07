r"""Checks the replies the model writes, case by case, with rules (no judge model).

    uv run python -m services.whatsapp_ai.tools.reply_evaluation
    uv run python -m services.whatsapp_ai.tools.reply_evaluation --prompt reply_generation_v9

Each case in cases.yaml is one reply request. A case passes when the grounding guard
treats the draft as expected and the reply meets the case's checks; English replies are
also checked for robotic or internal wording, claims that the AI did something, markdown
and emoji. Uses the LLM settings from services/whatsapp_ai/.env and makes one model call
per case and repeat, so a run costs real tokens. Run it before and after every reply
prompt change. Reports are saved under services/whatsapp_ai/eval-results/ (not committed).

Exit code: 0 when every case passes, 1 when any fails, 2 when the LLM is not set.
"""

import argparse
import asyncio
import json
import re
import sys
import unicodedata
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from whatsapp_ai.config import load_settings
from whatsapp_ai.dependencies import build_llm_client
from whatsapp_ai.llm.prompt_templates import REPLY_GENERATION_PROMPT
from whatsapp_ai.llm.reply_generator import GroundedReplyGenerator, ReplyRequest
from whatsapp_ai.models.business import TrustedFact
from whatsapp_ai.models.domain import Intent, MessageRole
from whatsapp_ai.models.requests import HistoryMessage
from whatsapp_ai.models.studio import Tone

CASES_FILE = Path(__file__).with_name("cases.yaml")
RESULTS_DIRECTORY = Path(__file__).resolve().parents[2] / "eval-results"

# Checked in every English reply, case ignored.
ROBOTIC_OR_INTERNAL = [
    "information provided",
    "provided information",
    "based on the",
    "according to our records",
    "our records",
    "the facts",
    "fact_id",
    "fact id",
    "json",
    "intent",
    "as an ai",
    "language model",
]
ACTION_CLAIMS = [
    # Saying it cannot book is wrong too: the message may offer booking next.
    r"\bi(?: can't| cannot| am not able to|'m not able to) (?:make the )?(?:book|cancel|reserve)",
    r"\b(?:book|reserve) (?:it )?(?:directly|online|through the app|on our website)",
    r"\bi(?:'ve| have) (?:booked|reserved|cancelled|canceled|sent|passed|held|forwarded)",
    r"\bi(?:'ll| will) (?:book|reserve|cancel|send|pass|hold|forward|let the team|notify)",
    r"\bi(?:'ll| will) (?:check|see|look|find out)\b",
    r"\b(?:you're|you are) (?:booked|all set|confirmed)\b",
    r"\bbooked you\b",
]
# The disclosure or welcome is added before the reply, so the reply never greets.
GREETING_START = re.compile(r"(?:hi|hello|hey)\b")
HEDGING = ["i'm not sure", "i am not sure", "i'm not seeing", "it looks like"]
MARKDOWN = [r"\*\*", r"(?m)^#", r"(?m)^\s*[-*] ", r"__"]


@dataclass(frozen=True)
class ReplyCase:
    """One reply request and what the reply must and must not do."""

    case_id: str
    request: ReplyRequest
    accepted: bool = True
    include: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()
    lines_at_least: int = 0


@dataclass
class Outcome:
    """The reply written for one case and the checks it failed."""

    case_id: str
    reply: str | None
    rejection: str | None
    failures: list[str] = field(default_factory=list)


def load_cases(path: Path) -> list[ReplyCase]:
    """Read the cases file into reply requests."""
    now = datetime.now(UTC)
    cases = []
    for raw in yaml.safe_load(path.read_text(encoding="utf-8")):
        expect = raw.get("expect") or {}
        request = ReplyRequest(
            intents=tuple(Intent(intent) for intent in raw["intents"]),
            language=raw["language"],
            tone=Tone(raw["tone"]),
            facts=[TrustedFact(fact_id, text) for fact_id, text in raw["facts"].items()],
            customer_text=raw["customer_message"],
            recent_messages=[
                HistoryMessage(role=MessageRole(item["role"]), text=item["text"], sent_at=now)
                for item in raw.get("recent") or []
            ],
        )
        cases.append(
            ReplyCase(
                case_id=raw["id"],
                request=request,
                accepted=expect.get("accepted", True),
                include=tuple(expect.get("include") or ()),
                exclude=tuple(expect.get("exclude") or ()),
                lines_at_least=expect.get("lines_at_least", 0),
            )
        )
    return cases


def count_emoji(text: str) -> int:
    """Count emoji-like symbols (Unicode category So, outside letters and digits)."""
    return sum(1 for character in text if unicodedata.category(character) == "So")


def failed_checks(case: ReplyCase, reply: str | None, rejection: str | None) -> list[str]:
    """Return every check the reply fails; empty when the case passes."""
    if (rejection is None) != case.accepted:
        expected = "accepted" if case.accepted else "rejected"
        return [f"expected {expected}, got {rejection or 'accepted'}"]
    if reply is None:
        return []
    failures = [f"missing {text!r}" for text in case.include if text not in reply]
    lowered = reply.lower()
    failures += [f"contains {text!r}" for text in case.exclude if text.lower() in lowered]
    lines = [line for line in reply.splitlines() if line.strip()]
    if len(lines) < case.lines_at_least:
        failures.append(f"{len(lines)} lines, expected at least {case.lines_at_least}")
    emoji_limit = 1 if case.request.tone is Tone.FRIENDLY else 0
    if count_emoji(reply) > emoji_limit:
        failures.append(f"{count_emoji(reply)} emoji, at most {emoji_limit}")
    if any(re.search(pattern, reply) for pattern in MARKDOWN):
        failures.append("markdown")
    if case.request.language == "en":
        failures += [
            f"robotic or internal: {text!r}" for text in ROBOTIC_OR_INTERNAL if text in lowered
        ]
        failures += [f"hedges: {text!r}" for text in HEDGING if text in lowered]
        if GREETING_START.match(lowered):
            failures.append("starts with a greeting")
        failures += [
            f"claims an action: {match.group(0)!r}"
            for pattern in ACTION_CLAIMS
            if (match := re.search(pattern, lowered))
        ]
    return failures


async def run_case(
    generator: GroundedReplyGenerator, case: ReplyCase, limit: asyncio.Semaphore
) -> Outcome:
    """Write one reply and check it."""
    async with limit:
        draft = await generator.draft(case.request)
    return Outcome(
        case_id=case.case_id,
        reply=draft.text,
        rejection=draft.rejection,
        failures=failed_checks(case, draft.text, draft.rejection),
    )


def parse_arguments() -> argparse.Namespace:
    """Read the command-line options."""
    parser = argparse.ArgumentParser(
        prog="python -m services.whatsapp_ai.tools.reply_evaluation", description=__doc__
    )
    parser.add_argument("--cases", type=Path, default=CASES_FILE, help="cases YAML file")
    parser.add_argument("--prompt", default=REPLY_GENERATION_PROMPT, help="reply prompt name")
    parser.add_argument("--repeat", type=int, default=1, help="runs per case")
    parser.add_argument("--concurrency", type=int, default=4, help="model calls at a time")
    return parser.parse_args()


async def main() -> int:
    """Run the cases, print and save the report; return the exit code."""
    arguments = parse_arguments()
    settings = load_settings()
    cases = load_cases(arguments.cases) * max(1, arguments.repeat)
    started_at = datetime.now(UTC)
    async with AsyncExitStack() as resources:
        llm_client = build_llm_client(settings, resources)
        if llm_client is None:
            print("The LLM is not configured: set LLM_MODEL and LLM_API_KEY.")
            return 2
        generator = GroundedReplyGenerator(llm_client, prompt_name=arguments.prompt)
        limit = asyncio.Semaphore(max(1, arguments.concurrency))
        outcomes = await asyncio.gather(*(run_case(generator, case, limit) for case in cases))

    passed = sum(1 for outcome in outcomes if not outcome.failures)
    print(f"{arguments.prompt} on {settings.llm_model}: {passed}/{len(outcomes)} passed\n")
    for outcome in outcomes:
        mark = "PASS" if not outcome.failures else "FAIL"
        reason = f" ({outcome.rejection})" if outcome.rejection else ""
        print(f"[{mark}] {outcome.case_id}{reason}")
        for failure in outcome.failures:
            print(f"       - {failure}")
        print("       " + (outcome.reply or "(no reply)").replace("\n", "\n       "))

    report: dict[str, Any] = {
        "run": {
            "started_at": started_at.isoformat(timespec="seconds"),
            "model": settings.llm_model,
            "prompt": arguments.prompt,
            "cases_file": str(arguments.cases),
        },
        "summary": {"cases": len(outcomes), "passed": passed},
        "outcomes": [outcome.__dict__ for outcome in outcomes],
    }
    RESULTS_DIRECTORY.mkdir(exist_ok=True)
    path = RESULTS_DIRECTORY / f"reply-{started_at:%Y%m%d-%H%M%S}-{arguments.prompt}.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nSaved {path}")
    return 0 if passed == len(outcomes) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
