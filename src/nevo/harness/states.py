"""The named /me states (harness spec sections 3 and 4).

Every scenario here can be stood up on its own (scripts/seed_me_scenario.py)
and is asserted by name (tests/integration/test_me_harness.py). The names the
frontend's in-memory scenarios use (frontend/src/scenarios) are kept, so a
state Lydia looks at in the dashboard is the same state the server seeds.

Section 3, by axis, and where each is reached:

Account     unverified, verified, under-18 outstanding / dormant / granted,
            locked out after three wrong attempts.
Tier        free 3, standard 12, full 25, asked for more than full.
Allowance   unused (free and paid), partly used, exhausted, just before a
            reset (calendar month on free, purchase anniversary on paid).
Payment     none, taking payment, confirming, a checkout left unfinished,
            abandoned, failed, paid, paid late on an old checkout page, paid
            twice through the abandoned page.
Renewal     approaching the first reminder, approaching the second (the lapse).
Material    nothing uploaded, parsing, prepared, not prepared, the three
            upload refusals (consent, upgrade, contact), a hard refusal, a
            flagged release, a refusal of Nevo's own generated text.
Mastery     each level at reached / working / not / absent, reading at /
            support / none, no data at all.
Mechanism   no co-construction, one block, almost all co-construction, a
            learner at a co-construction block about to enter and leave it.
Calibration the engine recalibrating off the lesson just finished.
Corpus      a subject named, and none (decision trace: subject missing).

Not seedable on the server, because the server holds no state for them: a
check slow enough to show the long hold (client timing), and paper capture
(photos are never stored, ADR 0009). Those stay with the frontend's
in-memory scenarios.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from nevo.harness.seed import Block, LearnerState, OwnLesson, Prediction, Purchase
from nevo.me.usage import month_window


def _now(moment: datetime) -> datetime:
    return moment


def _month_end(moment: datetime) -> datetime:
    """An hour before the Lagos calendar month resets."""

    return month_window(moment)[1] - timedelta(hours=1)


@dataclass(frozen=True)
class Scenario:
    state: LearnerState
    #: What a person would recognise it as.
    claim: str
    #: The moment it is seeded at, from the real one.
    clock: Callable[[datetime], datetime] = _now
    tags: tuple[str, ...] = field(default_factory=tuple)


OSMOSIS = OwnLesson(key="osmosis", title="Osmosis", subject="Biology")
READY = (
    OwnLesson(key="osmosis", title="Osmosis", subject="Biology", progress="completed"),
    OwnLesson(key="cells", title="Cell structure", subject="Biology", progress="in_progress"),
    OwnLesson(key="enzymes", title="Enzymes", subject="Biology"),
)
STANDARD = Purchase(tier="monthly_12", starts=-10, ends=20)
FULL = Purchase(tier="monthly_25", starts=-10, ends=20)
TEAM_MONTH = Purchase(tier="monthly_25", starts=-0.01, ends=30)
TEAM_LESSONS = (
    OwnLesson(
        key="interest",
        title="Simple interest",
        subject="Mathematics",
        blocks=(
            Block("What interest is", check=True),
            Block("Working out simple interest", "co_construction"),
            Block("Where it is used", check=True),
        ),
    ),
    OwnLesson(
        key="revolution",
        title="The French Revolution",
        subject="History",
        blocks=(Block("Causes", check=True), Block("The Terror"), Block("Napoleon")),
    ),
)

_all: list[tuple[str, Scenario]] = [
    # Account.
    (
        "january-learner-nothing-yet",
        Scenario(
            LearnerState("january-learner-nothing-yet"),
            "A new learner with no uploads, no payment and no mastery data at all.",
        ),
    ),
    (
        "unverified",
        Scenario(
            LearnerState("unverified", verified=False),
            "Registered, email not yet confirmed.",
        ),
    ),
    (
        "locked-out",
        Scenario(
            LearnerState("locked-out", locked_out=True),
            "Three wrong passwords: paused for three minutes.",
        ),
    ),
    (
        "under-18-guardian-waiting",
        Scenario(
            LearnerState("under-18-guardian-waiting", adult=False, consent="outstanding"),
            "Under 18, guardian named two days ago, no answer: uploads wait on consent.",
        ),
    ),
    (
        "under-18-no-guardian-named",
        Scenario(
            LearnerState(
                "under-18-no-guardian-named",
                adult=False,
                consent="outstanding",
                guardian_named=False,
            ),
            "Under 18 and nobody named yet.",
        ),
    ),
    (
        "under-18-guardian-past-fourteen-days",
        Scenario(
            LearnerState("under-18-guardian-past-fourteen-days", adult=False, consent="dormant"),
            "Under 18, guardian named fifteen days ago, never answered.",
        ),
    ),
    (
        "under-18-guardian-consented",
        Scenario(
            LearnerState("under-18-guardian-consented", adult=False, consent="granted"),
            "Under 18, guardian consented: uploads open.",
        ),
    ),
    (
        "guardian-consents-mid-lesson",
        Scenario(
            LearnerState(
                "guardian-consents-mid-lesson",
                adult=False,
                consent="outstanding",
                lessons=(OwnLesson(key="cells", title="Cell structure", progress="in_progress"),),
            ),
            "A lesson open part way, guardian not yet answered. Open the guardian link "
            "to consent: the lesson keeps its place and uploads open.",
            tags=("interaction",),
        ),
    ),
    # Tier and allowance.
    (
        "free-partly-used",
        Scenario(
            LearnerState("free-partly-used", uploads_used=1, lessons=(OSMOSIS,)),
            "Free, one of three lessons used this month.",
        ),
    ),
    (
        "free-exhausted",
        Scenario(
            LearnerState("free-exhausted", uploads_used=3, lessons=READY),
            "Free, three of three used: an upload is refused with an upgrade offer.",
        ),
    ),
    (
        "free-day-before-reset",
        Scenario(
            LearnerState("free-day-before-reset", uploads_used=3, lessons=READY),
            "Free and exhausted, an hour before the calendar month resets.",
            clock=_month_end,
        ),
    ),
    (
        "standard-running",
        Scenario(
            LearnerState("standard-running", purchases=(STANDARD,), uploads_used=4, lessons=READY),
            "Standard, twenty days left, four of twelve used.",
        ),
    ),
    (
        "standard-exhausted",
        Scenario(
            LearnerState("standard-exhausted", purchases=(STANDARD,), uploads_used=12),
            "Standard, twelve of twelve: refused with an offer of Full.",
        ),
    ),
    (
        "standard-day-before-reset",
        Scenario(
            LearnerState(
                "standard-day-before-reset",
                purchases=(Purchase(tier="monthly_12", starts=-29.9, ends=0.1),),
                uploads_used=12,
            ),
            "Standard and exhausted, two hours before the purchase anniversary.",
        ),
    ),
    (
        "full-running",
        Scenario(
            LearnerState("full-running", purchases=(FULL,), uploads_used=5),
            "Full, twenty five a month, five used.",
        ),
    ),
    (
        "paid-allowance-unused",
        Scenario(
            LearnerState(
                "paid-allowance-unused",
                purchases=(Purchase(tier="monthly_12", starts=-0.5, ends=29.5),),
            ),
            "Standard, paid twelve hours ago, none of twelve used.",
        ),
    ),
    (
        "full-exhausted-asks-for-more",
        Scenario(
            LearnerState("full-exhausted-asks-for-more", purchases=(FULL,), uploads_used=25),
            "Full and exhausted: there is no bigger tier, so the offer is to get in touch.",
        ),
    ),
    # Payment.
    (
        "taking-payment",
        Scenario(
            LearnerState(
                "taking-payment",
                purchases=(Purchase(tier="monthly_12", status="pending", age_minutes=1),),
            ),
            "A checkout begun a minute ago, still on Paystack's page.",
        ),
    ),
    (
        "checkout-left-unfinished",
        Scenario(
            LearnerState(
                "checkout-left-unfinished",
                purchases=(Purchase(tier="monthly_12", status="pending", age_minutes=180),),
            ),
            "A checkout begun three hours ago and never finished: Paystack has not said"
            " it was paid or left.",
        ),
    ),
    (
        "payment-confirming",
        Scenario(
            LearnerState(
                "payment-confirming",
                purchases=(Purchase(tier="monthly_12", status="pending"),),
            ),
            "Back from Paystack, the webhook not yet in.",
        ),
    ),
    (
        "return-from-paystack-confirming",
        Scenario(
            LearnerState(
                "return-from-paystack-confirming",
                purchases=(Purchase(tier="monthly_12", status="pending"),),
            ),
            "Returned to /me/billing/complete while still confirming.",
        ),
    ),
    (
        "return-from-paystack-abandoned",
        Scenario(
            LearnerState(
                "return-from-paystack-abandoned",
                purchases=(Purchase(tier="monthly_12", status="abandoned", age_minutes=90),),
            ),
            "Left Paystack's page without paying; the page can be reopened.",
        ),
    ),
    (
        "return-from-paystack-failed",
        Scenario(
            LearnerState(
                "return-from-paystack-failed",
                purchases=(Purchase(tier="monthly_12", status="failed"),),
            ),
            "The card was declined.",
        ),
    ),
    (
        "return-from-paystack-paid",
        Scenario(
            LearnerState(
                "return-from-paystack-paid",
                purchases=(Purchase(tier="monthly_12", starts=-0.01, ends=30),),
            ),
            "Paid a minute ago: Standard for thirty days.",
        ),
    ),
    (
        "late-payment-from-old-checkout",
        Scenario(
            LearnerState(
                "late-payment-from-old-checkout",
                purchases=(
                    Purchase(tier="monthly_12", status="abandoned", age_minutes=2 * 24 * 60),
                ),
            ),
            "A checkout left two days ago, then paid on that old page: the payment is"
            " honoured when it lands (Lydia, 2 Dec).",
            tags=("interaction",),
        ),
    ),
    (
        "paid-twice-through-abandoned-page",
        Scenario(
            LearnerState(
                "paid-twice-through-abandoned-page",
                purchases=(
                    Purchase(tier="monthly_12", starts=-0.02, ends=30),
                    Purchase(tier="monthly_12", starts=-0.01, ends=60, double_paid=True),
                ),
            ),
            "Paid on a new checkout and then on the abandoned page: both months kept, told.",
            tags=("interaction",),
        ),
    ),
    # Renewal.
    (
        "renewal-first-reminder-due",
        Scenario(
            LearnerState(
                "renewal-first-reminder-due",
                purchases=(Purchase(tier="monthly_12", starts=-23.5, ends=6.5),),
            ),
            "Six and a half days left, the seven-day reminder not yet sent.",
        ),
    ),
    (
        "renewal-lapse-notice-due",
        Scenario(
            LearnerState(
                "renewal-lapse-notice-due",
                purchases=(Purchase(tier="monthly_12", starts=-30, ends=-0.1, reminder_sent=True),),
            ),
            "The month ran out two hours ago; the lapse notice is due.",
        ),
    ),
    (
        "lapsed-to-free",
        Scenario(
            LearnerState(
                "lapsed-to-free",
                purchases=(
                    Purchase(
                        tier="monthly_12",
                        starts=-40,
                        ends=-10,
                        reminder_sent=True,
                        lapse_notice_sent=True,
                    ),
                ),
                lessons=READY,
            ),
            "A paid month ended ten days ago: back on free, told when it ended.",
        ),
    ),
    # Material.
    (
        "lesson-waiting-part-way",
        Scenario(
            LearnerState(
                "lesson-waiting-part-way",
                uploads_used=1,
                lessons=(OwnLesson(key="cells", title="Cell structure", progress="in_progress"),),
            ),
            "One lesson begun and left part way.",
        ),
    ),
    (
        "finished-everything",
        Scenario(
            LearnerState(
                "finished-everything",
                uploads_used=2,
                lessons=(
                    OwnLesson(key="osmosis", title="Osmosis", progress="completed"),
                    OwnLesson(key="cells", title="Cell structure", progress="completed"),
                ),
            ),
            "Every lesson finished.",
        ),
    ),
    (
        "upload-parsing-and-not-prepared",
        Scenario(
            LearnerState(
                "upload-parsing-and-not-prepared",
                uploads_used=2,
                lessons=(
                    OwnLesson(key="parsing", title="Photosynthesis", status="processing"),
                    OwnLesson(key="failed", title="Respiration", status="failed"),
                ),
            ),
            "One upload still being prepared, one Nevo could not prepare.",
        ),
    ),
    (
        "hard-refusal-on-own-upload",
        Scenario(
            LearnerState(
                "hard-refusal-on-own-upload",
                uploads_used=1,
                lessons=(OwnLesson(key="held", title="Held passage", refusal="hard"),),
            ),
            "A passage of the learner's own upload refused outright (ruling A).",
        ),
    ),
    (
        "flagged-passage-released",
        Scenario(
            LearnerState(
                "flagged-passage-released",
                uploads_used=1,
                lessons=(OwnLesson(key="novel", title="Things Fall Apart", refusal="flagged"),),
            ),
            "A flagged passage released to the learner with the page named.",
        ),
    ),
    (
        "hard-refusal-on-generated-material",
        Scenario(
            LearnerState(
                "hard-refusal-on-generated-material",
                uploads_used=1,
                lessons=(OwnLesson(key="gen", title="Rates of reaction", refusal="generated"),),
            ),
            "Nevo's own generated text refused: no child-facing welfare line, nothing of"
            " the learner's named.",
            tags=("interaction",),
        ),
    ),
    # Mechanism (the decision trace's lesson_prepared).
    (
        "lesson-no-co-construction",
        Scenario(
            LearnerState(
                "lesson-no-co-construction",
                uploads_used=1,
                lessons=(
                    OwnLesson(
                        key="prose",
                        title="The French Revolution",
                        subject="History",
                        blocks=(Block("Causes"), Block("The Terror"), Block("Napoleon")),
                    ),
                ),
            ),
            "A lesson with no co-construction at all.",
        ),
    ),
    (
        "lesson-one-co-construction-block",
        Scenario(
            LearnerState(
                "lesson-one-co-construction-block",
                uploads_used=1,
                lessons=(
                    OwnLesson(
                        key="interest",
                        title="Simple interest",
                        subject="Mathematics",
                        blocks=(
                            Block("What interest is", check=True),
                            Block("Working out simple interest", "co_construction"),
                            Block("Where it is used", check=True),
                        ),
                    ),
                ),
            ),
            "A lesson with one co-construction block inside it.",
        ),
    ),
    (
        "lesson-mostly-co-construction",
        Scenario(
            LearnerState(
                "lesson-mostly-co-construction",
                uploads_used=1,
                lessons=(
                    OwnLesson(
                        key="algebra",
                        title="Linear equations",
                        subject="Mathematics",
                        blocks=(
                            Block("Balancing"),
                            Block("One step", "co_construction"),
                            Block("Two steps", "co_construction"),
                            Block("Brackets", "co_construction"),
                            Block("Both sides", "co_construction"),
                        ),
                    ),
                ),
            ),
            "A lesson that is almost entirely co-construction.",
        ),
    ),
    (
        "inside-a-co-construction-block",
        Scenario(
            LearnerState(
                "inside-a-co-construction-block",
                uploads_used=1,
                lessons=(
                    OwnLesson(
                        key="interest",
                        title="Simple interest",
                        subject="Mathematics",
                        blocks=(
                            Block("What interest is", check=True),
                            Block("Working out simple interest", "co_construction"),
                            Block("Where it is used", check=True),
                        ),
                        progress="in_progress",
                        at_block=2,
                    ),
                ),
            ),
            "Part way through a lesson, at its co-construction block: work through it"
            " and the lesson goes back to explanation.",
            tags=("interaction",),
        ),
    ),
    # Prerequisites and corpus (the decision trace's lesson_start).
    (
        "prerequisite-held-back",
        Scenario(
            LearnerState(
                "prerequisite-held-back",
                uploads_used=1,
                lessons=(
                    OwnLesson(
                        key="fractions",
                        title="Fractions",
                        subject="Mathematics",
                        blocks=(
                            Block("Parts of a whole"),
                            Block("Adding fractions", needs=("Parts of a whole",)),
                        ),
                    ),
                ),
            ),
            "Adding fractions waits on parts of a whole, which is not mastered.",
        ),
    ),
    (
        "prerequisite-met",
        Scenario(
            LearnerState(
                "prerequisite-met",
                uploads_used=1,
                lessons=(
                    OwnLesson(
                        key="fractions",
                        title="Fractions",
                        subject="Mathematics",
                        blocks=(
                            Block("Parts of a whole"),
                            Block("Adding fractions", needs=("Parts of a whole",)),
                        ),
                    ),
                ),
                mastered=("Parts of a whole",),
            ),
            "Parts of a whole mastered, so the engine goes on to adding fractions.",
        ),
    ),
    (
        "subject-with-no-grounding",
        Scenario(
            LearnerState(
                "subject-with-no-grounding",
                uploads_used=1,
                lessons=(
                    OwnLesson(
                        key="course",
                        title="Week 3 seminar notes",
                        blocks=(Block("Argument"), Block("Counter-argument")),
                    ),
                ),
            ),
            "An upload with no subject, the ordinary university case: it is still taught.",
            tags=("interaction",),
        ),
    ),
    # Mastery.
    (
        "progress-locked-on-free",
        Scenario(
            LearnerState(
                "progress-locked-on-free",
                uploads_used=1,
                lessons=(OSMOSIS,),
                mastery={"Osmosis": {"knowledge": "reached"}},
            ),
            "Mastery exists but the learner is on free: the view is locked.",
        ),
    ),
    (
        "mastery-absent-on-every-level",
        Scenario(
            LearnerState(
                "mastery-absent-on-every-level",
                purchases=(STANDARD,),
                uploads_used=1,
                lessons=(OSMOSIS,),
                reading={"Osmosis": "at"},
            ),
            "A concept with reading evidence and no level evidence: absent on every level.",
            tags=("interaction",),
        ),
    ),
    (
        "mastery-every-state",
        Scenario(
            LearnerState(
                "mastery-every-state",
                purchases=(STANDARD,),
                uploads_used=1,
                lessons=(OSMOSIS,),
                mastery={
                    "Osmosis": {
                        "knowledge": "reached",
                        "application": "working",
                        "analysis": "not",
                    },
                    "Diffusion": {"knowledge": "working", "application": "not"},
                    "Active transport": {"knowledge": "not"},
                    "Water potential": {
                        "knowledge": "reached",
                        "application": "reached",
                        "analysis": "reached",
                    },
                },
                reading={"Osmosis": "at", "Diffusion": "support", "Active transport": "none"},
            ),
            "Every level at reached, working, not and absent; reading at, support and none.",
        ),
    ),
    # Calibration.
    (
        "calibration-after-lesson",
        Scenario(
            LearnerState(
                "calibration-after-lesson",
                purchases=(STANDARD,),
                uploads_used=1,
                lessons=(OwnLesson(key="osmosis", title="Osmosis", progress="completed"),),
                predictions=(
                    Prediction(
                        lesson="osmosis",
                        predicted="analysis",
                        answers=(("knowledge", True), ("application", True), ("analysis", False)),
                    ),
                ),
            ),
            "Predicted analysis, reached application: the engine recalibrates.",
        ),
    ),
    # Interactions (section 4).
    (
        "exhausted-while-payment-confirming",
        Scenario(
            LearnerState(
                "exhausted-while-payment-confirming",
                uploads_used=3,
                lessons=READY,
                purchases=(Purchase(tier="monthly_12", status="pending"),),
            ),
            "Free used up while a Standard payment confirms: not invited to buy it again.",
            tags=("interaction",),
        ),
    ),
    (
        "confirming-while-renewal-due",
        Scenario(
            LearnerState(
                "confirming-while-renewal-due",
                purchases=(
                    Purchase(tier="monthly_12", starts=-23.5, ends=6.5),
                    Purchase(tier="monthly_12", status="pending"),
                ),
            ),
            "A renewal payment confirming while the seven-day reminder is due.",
            tags=("interaction",),
        ),
    ),
    # Team testing from Thu 10 Dec (ME-K8). Each a confirmed, onboarded adult
    # on Full with a fresh month, so the allowance is 25 real uploads, and two
    # unstarted lessons so a new tester's library isn't empty.
    *(
        (
            f"team-{number}",
            Scenario(
                LearnerState(
                    f"team-{number}",
                    purchases=(TEAM_MONTH,),
                    lessons=TEAM_LESSONS,
                ),
                "A team tester: Full, a month just begun, two lessons ready.",
                tags=("team",),
            ),
        )
        for number in range(1, 7)
    ),
]

SCENARIOS: dict[str, Scenario] = dict(_all)
assert len(SCENARIOS) == len(_all), "two scenarios share a name"
for _name, _scenario in SCENARIOS.items():
    assert _scenario.state.name == _name, f"{_name} seeds {_scenario.state.name}"
