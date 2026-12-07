"""Does the engine level a question the way a WAEC examiner does?

Lydia's corpus (28 Nov 2026) holds 144 WAEC cases where the examiner names
what candidates failed to do, and she levelled each from that failure. This
gives each case's question to the model the parser uses, with the parser's
own level rule (nevo.content_parsing.levels.LEVEL_RULE, the same words), and
compares the two.

On demand, not on every release: it makes 144 model calls (about two cents on
Haiku). Run it when the level rule or the parse model changes.

    PYTHONPATH=src .venv/bin/python scripts/waec_level_test.py

Reads AI_ANTHROPIC_API_KEY and AI_ANTHROPIC_MODEL from .env, as the gateway
does. Writes evaluations/waec_level_results.md and prints the headline.

Caveat, from Lydia's own note: the level is hers, not WAEC's. WAEC publishes
no level taxonomy. Agreement here means the engine agrees with her reading of
the examiner, which is the closest thing to a Nigerian standard there is.
"""

import argparse
import asyncio
import json
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from nevo.ai_gateway.claude import ClaudeRestProvider
from nevo.content_parsing.levels import LEVEL_RULE
from nevo.domain.ai_gateway.entities import ProviderRequest

ROOT = Path(__file__).resolve().parents[1]
CASES = ROOT / "evaluations" / "waec_level_cases.json"
RESULTS = ROOT / "evaluations" / "waec_level_results.md"
LEVELS = ("knowledge", "application", "analysis")
UNCLEAR = "omitted"

SYSTEM = (
    "You level assessment questions for a Nigerian secondary school lesson. "
    "For the question you are given, "
    + LEVEL_RULE
    + ' Reply with JSON only: {"masteryLevel": "knowledge"|"application"|"analysis"}, '
    "or {} if the level is unclear."
)


#: Lydia, 2 Dec: levels belong to steps, not questions. One question can ask
#: for recall in one part and judgement in another, and the examiner's report
#: names the part candidates failed. So the step is what is levelled: the
#: model gets the question and the part at issue, and levels that part.
STEP_SYSTEM = (
    "You level assessment questions for a Nigerian secondary school lesson. "
    "A question can ask for several things, each its own step, and each step "
    "has its own level. Level only the step you are pointed to. For that step, "
    + LEVEL_RULE
    + ' Reply with JSON only: {"masteryLevel": "knowledge"|"application"|"analysis"}, '
    "or {} if the level is unclear."
)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", extra="ignore")

    key: str = Field(default="", validation_alias="AI_ANTHROPIC_API_KEY")
    base: str = Field(
        default="https://api.anthropic.com/v1", validation_alias="AI_ANTHROPIC_BASE_URL"
    )
    #: The parser's model: production leaves AI_ANTHROPIC_MODEL unset, so this default.
    model: str = Field(default="claude-haiku-4-5", validation_alias="AI_ANTHROPIC_MODEL")
    version: str = Field(default="2023-06-01", validation_alias="AI_ANTHROPIC_VERSION")


def load_cases() -> list[dict]:
    return json.loads(CASES.read_text())["cases"]


#: Below this the corpus holds a heading ("COMPREHENSION", "Summary"), not a
#: question: 42 of the 144. Nobody can level a heading, so they are set aside
#: and counted rather than scored as the engine's misses.
MIN_QUESTION = 60


def question_text(case: dict) -> str:
    """The question as a pupil sees it; 13 cases have only the examiner's demand."""
    return case["question"] or case["demand"] or ""


def usable(case: dict) -> bool:
    return len(question_text(case)) >= MIN_QUESTION


def parse_level(text: str) -> str:
    start, end = text.find("{"), text.rfind("}")
    try:
        level = json.loads(text[start : end + 1]).get("masteryLevel")
    except (ValueError, AttributeError):
        return UNCLEAR
    return level if level in LEVELS else UNCLEAR


async def level_of(
    provider: ClaudeRestProvider, case: dict, gate: asyncio.Semaphore, *, by_step: bool
) -> str:
    user = f"Subject: {case['subject']}, {case['stage']}.\n\nQuestion:\n{question_text(case)}"
    if by_step:
        # The step the examiner named: what candidates were asked to do and
        # did not. Its wording, not the examiner's level, is all that is given.
        user += f"\n\nThe step to level: {case['examinerObservation']}"
    async with gate:
        response = await provider.generate(
            ProviderRequest(
                system_instruction=STEP_SYSTEM if by_step else SYSTEM,
                user_content=user,
                max_output_tokens=60,
            )
        )
    return parse_level(response.text)


def report(
    cases: list[dict], engine: list[str], model: str, *, set_aside: int, by_step: bool
) -> str:
    agree = sum(e == c["examinerLevel"] for c, e in zip(cases, engine, strict=True))
    omitted = engine.count(UNCLEAR)
    pairs = Counter((c["examinerLevel"], e) for c, e in zip(cases, engine, strict=True))
    lines = [
        "# WAEC level test",
        "",
        f"Run {datetime.now(UTC):%d %b %Y %H:%M} UTC on {model}. "
        f"{len(cases) + set_aside} cases from Lydia's corpus; {set_aside} set aside because "
        "the corpus has only a heading for the question, so "
        f"{len(cases)} scored. "
        + (
            "Levelled by step: the part of the question the examiner named."
            if by_step
            else "Levelled by whole question."
        ),
        "",
        f"**Engine agrees with the examiner on {agree} of {len(cases)} "
        f"({agree / len(cases):.0%}).** It declined to level {omitted}.",
        "",
        "## Examiner (rows) against engine (columns)",
        "",
        "| examiner \\ engine | " + " | ".join((*LEVELS, UNCLEAR)) + " | agree |",
        "|---|" + "---|" * (len(LEVELS) + 2),
    ]
    for level in LEVELS:
        row = [pairs[(level, e)] for e in (*LEVELS, UNCLEAR)]
        total = sum(row)
        lines.append(
            f"| {level} | " + " | ".join(map(str, row)) + f" | {pairs[(level, level)]}/{total} |"
        )
    lines += ["", "## By subject", ""]
    for subject in sorted({c["subject"] for c in cases}):
        idx = [i for i, c in enumerate(cases) if c["subject"] == subject]
        hit = sum(engine[i] == cases[i]["examinerLevel"] for i in idx)
        lines.append(f"- {subject}: {hit} of {len(idx)} ({hit / len(idx):.0%})")
    lines += ["", "## Every disagreement", ""]
    for case, level in zip(cases, engine, strict=True):
        if level != case["examinerLevel"]:
            lines.append(
                f"- **{case['id']}** ({case['subject']}, {case['concept']}): examiner "
                f"{case['examinerLevel']}, engine {level}. Failed: "
                f'"{case["examinerObservation"]}". {case["source"]}.'
            )
    return "\n".join(lines) + "\n"


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--limit", type=int, help="first N cases only, to try it cheaply")
    parser.add_argument(
        "--whole-question",
        action="store_true",
        help="level the whole question, as before 2 Dec, instead of the named step",
    )
    args = parser.parse_args()
    settings = Settings()
    if not settings.key:
        raise SystemExit("AI_ANTHROPIC_API_KEY is not set")
    every = load_cases()[: args.limit]
    cases = [c for c in every if usable(c)]
    provider = ClaudeRestProvider(
        api_key=settings.key,
        model=settings.model,
        base_url=settings.base,
        anthropic_version=settings.version,
        timeout_seconds=60,
        prompt_caching_enabled=False,
    )
    gate = asyncio.Semaphore(8)
    try:
        engine = await asyncio.gather(
            *(level_of(provider, c, gate, by_step=not args.whole_question) for c in cases)
        )
    finally:
        await provider.close()
    text = report(
        cases,
        list(engine),
        settings.model,
        set_aside=len(every) - len(cases),
        by_step=not args.whole_question,
    )
    RESULTS.write_text(text)
    print("\n".join(text.splitlines()[:20]))
    print(f"\nFull results: {RESULTS.relative_to(ROOT)}")


if __name__ == "__main__":
    asyncio.run(main())
