"""The Lesson repairs page: what was found, what changed and what failed."""

from html import escape
from typing import Any

from nevo.ops.dashboard.pages import card, table, tile
from nevo.ops.dashboard.shell import Period, page

KINDS = {
    "calculation_steps": "Calculation steps lost",
    "raw_text": "Text kept from the file",
    "reading_versions": "No simpler or longer version",
    "check_help": "No hint on a check",
    "practice": "No Practice",
}
STATUSES = {
    "waiting": "Waiting",
    "working": "Being repaired",
    "repaired": "Repaired",
    "proposed": "With the teacher",
    "failed": "Failed",
    "undone": "Undone",
    "dismissed": "Left alone",
}


def words(code: str | None) -> str:
    return escape((code or "").replace("_", " ").capitalize()) or "—"


def _when(stamp: str | None) -> str:
    return escape(stamp[:16].replace("T", " ")) if stamp else "—"


def render(data: dict[str, Any], period: Period) -> str:
    counts = data["counts"]
    tiles = "".join(
        (
            tile("Found", str(data["found"])),
            tile("Repaired", str(counts["repaired"])),
            tile("With the teacher", str(counts["proposed"])),
            tile("Failed", str(counts["failed"]), "Tried once; needs a person", warn=True),
            tile(
                "Left alone",
                str(counts["dismissed"]),
                "Someone got there first, or nothing to add",
            ),
        )
    )
    run = data["lastRun"]
    last = (
        f"Last 12-hourly check: {_when(run['finishedAt'])}, {words(run['status'])}. "
        f"{escape(run['summary'] or '')}"
        if run
        else "The 12-hourly check has not run yet."
    )
    recurring = card(
        "Coming back",
        "The same cause in three or more lessons made in the last 7 days. "
        "This needs a fix in the lesson maker, not more repairs.",
        table(
            [("Cause", False), ("Lessons", True), ("Sections", True)],
            [
                [words(row["cause"]), str(row["lessons"]), str(row["sections"])]
                for row in data["recurring"]
            ],
            "Nothing is recurring.",
        ),
    )
    rows = card(
        "Every repair",
        f"Newest first, up to {data['rowLimit']}. {last}",
        table(
            [
                ("Found", False),
                ("Product", False),
                ("Lesson", False),
                ("Section", True),
                ("Fault", False),
                ("Cause", False),
                ("Result", False),
                ("Why", False),
            ],
            [
                [
                    _when(row["foundAt"]),
                    words(row["route"]),
                    escape(row["lessonId"]),
                    str(row["section"]),
                    KINDS[row["kind"]],
                    words(row["cause"]),
                    STATUSES[row["status"]],
                    words(row["note"]),
                ]
                for row in data["repairs"]
            ],
            "No faults were found in these dates.",
        ),
    )
    return page(
        active="Lesson repairs",
        title="Lesson repairs",
        lede="Faulty lesson sections and missing parts. Faults are checked after each upload, "
        "and everything every 12 hours. Audio and pictures are on the Lesson media pages.",
        body=f'<div class="tiles">{tiles}</div>{recurring}{rows}',
        period=period,
    )
