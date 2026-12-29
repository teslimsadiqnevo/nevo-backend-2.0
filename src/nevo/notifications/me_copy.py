"""Words a /me learner or guardian reads in an email, as Lydia wrote them.

APPROVED, 24 November 2026: docs/me/Nevo_Me_Copy_24Nov.md is the string
sheet, every /me string with the rules that govern it. Build to it exactly;
a change of wording is a change to that sheet first, and Lydia's to make.

Voice: plain, second person, calm. No fragments. No em dashes. Never
alarming on a refusal, never scolding on a delay.

Only the strings the backend sends live here. The screens (the guardian
field, the waiting screen, the 14-day message, the refusals, the locked
progress screen, calibration) are the app's, built from the same sheet.
"""

from dataclasses import dataclass
from typing import Literal

from nevo.me.tiers import Tier

APPROVED = True

# -- Identity ---------------------------------------------------------------

VERIFY_SUBJECT = "Your Nevo verification code"


def verify_paragraphs(*, first_name: str | None, code: str, minutes: int) -> list[str]:
    return [
        f"Hello {first_name or 'there'}, your Nevo verification code is {code}. "
        f"It works for the next {minutes} minutes. If you did not sign up for Nevo, "
        "you can ignore this email and nothing will happen."
    ]


def verify_text(*, first_name: str | None, code: str, minutes: int) -> str:
    return "\n\n".join(verify_paragraphs(first_name=first_name, code=code, minutes=minutes)) + "\n"


# -- Signing up with an address already in use (ME-K21) ----------------------

#: Lydia's wording (10 Dec): it opens with the likely reason (they forgot
#: they signed up), not with "someone tried", which reads as a break-in, and
#: the sign-in button is the email's whole job. False stops every send.
ALREADY_REGISTERED_APPROVED = True

ALREADY_REGISTERED_SUBJECT = "You already have a Nevo account"
ALREADY_REGISTERED_CTA = "Sign in"
ALREADY_REGISTERED_FOOTNOTE = (
    "If this was not you, nothing on your account has changed and you can ignore this email."
)


def already_registered_paragraphs(*, first_name: str | None) -> list[str]:
    return [
        f"Hello {first_name or 'there'},",
        "You already have a Nevo account with this email address, so we could not "
        "create a new one.",
        "Sign in with your password, or choose Forgot password on the sign-in page to "
        "set a new one.",
    ]


def already_registered_text(*, first_name: str | None, sign_in_url: str) -> str:
    return already_registered_email("me", first_name=first_name).text(sign_in_url)


#: Which account already holds the address, for the email that answers it.
#: Lydia's wording is the "me" one; the others are DRAFT variants of it (11
#: Dec), sent now and hers to confirm. Each keeps her shape: the likely reason
#: first, then the way in, with a button to the right sign-in page.
AlreadyRegisteredKind = Literal[
    "me", "school_staff", "staff_invited", "parent", "school_child", "closed"
]

#: Said to anyone whose account belongs to a school or a family: the /me
#: account they were trying to make needs an address of its own.
_DIFFERENT_ADDRESS = (
    "To use Nevo on your own as well, sign up again with a different email address."
)


@dataclass(frozen=True)
class AlreadyRegisteredEmail:
    subject: str
    paragraphs: list[str]
    #: The button's label, or None where there is no page to send them to.
    cta: str | None
    footnote: str = ALREADY_REGISTERED_FOOTNOTE
    preheader: str = "You already have an account. Sign in, or set a new password."

    def text(self, sign_in_url: str | None) -> str:
        lines = list(self.paragraphs)
        if self.cta and sign_in_url:
            lines.append(f"{self.cta}: {sign_in_url}")
        lines.append(self.footnote)
        return "\n\n".join(lines) + "\n"


def already_registered_email(
    kind: AlreadyRegisteredKind, *, first_name: str | None
) -> AlreadyRegisteredEmail:
    hello = f"Hello {first_name or 'there'},"
    if kind == "me":
        return AlreadyRegisteredEmail(
            ALREADY_REGISTERED_SUBJECT,
            already_registered_paragraphs(first_name=first_name),
            ALREADY_REGISTERED_CTA,
        )
    if kind == "school_staff":
        return AlreadyRegisteredEmail(
            ALREADY_REGISTERED_SUBJECT,
            [
                hello,
                "You already have a Nevo account with this email address through your "
                "school, so we could not create a new one.",
                "Sign in to your school account with your password, or choose Forgot "
                "password on the sign-in page to set a new one.",
                _DIFFERENT_ADDRESS,
            ],
            ALREADY_REGISTERED_CTA,
        )
    if kind == "staff_invited":
        return AlreadyRegisteredEmail(
            "Your school has already invited you to Nevo",
            [
                hello,
                "Your school has already invited you to Nevo with this email address, "
                "so we could not create a new account.",
                "Open the invitation email from your school to finish setting up your "
                "account. If you cannot find it, ask your school to send it again.",
                _DIFFERENT_ADDRESS,
            ],
            None,
            preheader="Your school has already invited you. Use their invitation email.",
        )
    if kind == "parent":
        return AlreadyRegisteredEmail(
            "You already have a Nevo parent account",
            [
                hello,
                "You already have a Nevo parent account with this email address, so we "
                "could not create a new one.",
                "Sign in with a code we send to this email address, or with your "
                "password if you have set one.",
                _DIFFERENT_ADDRESS,
            ],
            ALREADY_REGISTERED_CTA,
            preheader="You already have a parent account. Sign in with a code.",
        )
    if kind == "school_child":
        return AlreadyRegisteredEmail(
            ALREADY_REGISTERED_SUBJECT,
            [
                hello,
                "You already have a Nevo account with this email address through your "
                "school, so we could not create a new one.",
                "Sign in with your school code and your PIN. If you have forgotten your "
                "PIN, choose Forgot PIN on the sign-in page.",
                _DIFFERENT_ADDRESS,
            ],
            ALREADY_REGISTERED_CTA,
            preheader="You already have an account through your school.",
        )
    return AlreadyRegisteredEmail(
        "About your Nevo sign-up",
        [
            hello,
            "This email address belongs to a Nevo account that has been closed, so we "
            "could not create a new one.",
            "If you want to use Nevo with this address, write to support@nevolearning.com "
            "and we will help.",
        ],
        None,
        footnote="If this was not you, you can ignore this email.",
        preheader="This address belongs to a closed Nevo account.",
    )


# -- Guardian consent ---------------------------------------------------------


def guardian_subject(*, learner_first_name: str | None) -> str:
    return f"{learner_first_name or 'A learner'} needs your consent to use Nevo"


def guardian_paragraphs(*, learner_first_name: str | None) -> list[str]:
    name = learner_first_name or "A learner"
    return [
        "Hello,",
        f"{name} has named you as their parent or guardian. They want to use Nevo to "
        "study their own course material, and because they are under 18 we need your "
        "consent before they can upload anything.",
        "Nevo teaches a lesson to one learner at a time, adapting the level, pace and "
        "format as it reads how they are working.",
        "You do not need to create an account. The page below explains what Nevo does "
        "with their work and asks you to agree to it.",
    ]


GUARDIAN_CTA = "Read and give consent"


def guardian_footnote(*, learner_first_name: str | None) -> str:
    name = learner_first_name or "they"
    return (
        "If you were not expecting this, you can ignore this email and "
        f"{name} will not be able to upload anything."
    )


def guardian_text(*, learner_first_name: str | None, link: str) -> str:
    return (
        "\n\n".join(
            [
                *guardian_paragraphs(learner_first_name=learner_first_name),
                f"{GUARDIAN_CTA}: {link}",
                guardian_footnote(learner_first_name=learner_first_name),
            ]
        )
        + "\n"
    )


# -- Billing -----------------------------------------------------------------

RENEWAL_CTA = "Buy another month"


def renewal_subject(*, ends_on: str) -> str:
    """Seven days before the month ends."""

    return f"Your Nevo month ends on {ends_on}"


def renewal_paragraphs(*, first_name: str | None, ends_on: str) -> list[str]:
    return [
        f"Hello {first_name or 'there'}, your Nevo month ends on {ends_on}. Nothing renews "
        "on its own, so if you want to keep going, buy another month before then and "
        "your lessons carry on without a break."
    ]


#: The three renewal emails, in Lydia's words (28 December). The screen is
#: called Your Nevo month. Changing them needs her approval again.
RENEWING_CTA = "See Your Nevo month"


def renewing_subject(*, renews_on: str) -> str:
    """Seven days before a card is charged for the next month."""

    return f"Your Nevo month renews on {renews_on}"


def renewing_paragraphs(*, renews_on: str, tier: Tier, card_last_four: str) -> list[str]:
    return [
        f"Your Nevo month renews on {renews_on}. We will charge \u20a6{tier.total_naira:,} "
        f"to your card ending {card_last_four}, which is \u20a6{tier.price_naira:,} plus "
        f"\u20a6{tier.vat_naira:,} VAT.",
        "If you do not want it to renew, cancel it in Your Nevo month before then, and "
        "you keep the month you have already paid for.",
    ]


RENEWAL_DECLINED_SUBJECT = "Nevo could not renew your month"
RENEWAL_DECLINED_CTA = "Pay now"
RENEWAL_ENDED_CTA = "Start {tier_name} again"


def renewal_declined_paragraphs(*, card_last_four: str) -> list[str]:
    """The first refusal, while there are still tries to come."""

    return [
        f"We could not charge your card ending {card_last_four}, so your Nevo month has "
        "not renewed. Your lessons are all still here.",
        "We will try again tomorrow, or you can pay now from Your Nevo month.",
    ]


def renewal_ended_paragraphs(*, tier_name: str) -> list[str]:
    """After the last try. It names the drop to the free plan, never a suspension."""

    return [
        f"We will not try this card again. Your {tier_name} month has ended, so you are on "
        "the free three lessons a month for now.",
        "Your lessons and your progress are still here, and you can start "
        f"{tier_name} again whenever you are ready.",
    ]


#: Under the button. Frame 56's words, which win over the 24 Nov sheet
#: (Lydia's M17, 8 Dec; ME-K25).
RENEWAL_FOOTNOTE = "Nothing is deleted either way."

LAPSED_SUBJECT = "Your Nevo month ended today"


def lapsed_paragraphs(*, first_name: str | None) -> list[str]:
    """Frame 56, verbatim (M17, ME-K25). It carries no button."""

    return [
        f"Hello {first_name or 'there'}, your Nevo month ended today. Your lessons are "
        "all still here and you can keep opening them, and your progress comes back "
        "into view when you buy another month."
    ]


# -- A child who may be at risk ----------------------------------------------


def child_at_risk_subject(*, learner_first_name: str | None) -> str:
    """Lydia's words, 28 December. For general worry only, never possible harm."""

    return f"Please check in with {learner_first_name or 'your child'}"


def child_at_risk_paragraphs(*, learner_first_name: str | None, day: str) -> list[str]:
    name = learner_first_name or "your child"
    return [
        f"On {day}, something {name} wrote suggested they may be worried or unsafe. "
        f"The check can be wrong, and {name} is not in trouble.",
        "Please find a quiet moment to ask how they are. We do not pass on what was written.",
        f"If you think {name} is in danger now, call 112.",
    ]


@dataclass(frozen=True)
class Helpline:
    name: str
    numbers: tuple[str, ...]


#: Lydia's choice, 28 and 29 December. Each is rung by a person before this goes
#: live and again from time to time: a child must never be given a dead line.
HARM_HELPLINES = (
    Helpline("NAPTIP", ("627", "07030000203")),
    Helpline("The domestic and sexual violence line", ("0800 0333 333",)),
)
SELF_HARM_HELPLINES = (
    Helpline("SURPIN", ("0800 078 7746",)),
    Helpline("Safe Place Nigeria", ("0800 800 2000",)),
)


def _numbers(lines: tuple[Helpline, ...]) -> str:
    return " ".join(f"{line.name} on {' or '.join(line.numbers)}." for line in lines)


#: Lydia's words, 29 December, one paragraph to a constant.
NOT_YOUR_FAULT = (
    "Some things are bigger than Nevo can help with, and this is one of them. If someone "
    "is hurting you, or you do not feel safe, it is not your fault."
)
IN_DANGER = "If you are in danger right now, call 112."
LISTEN_TO_CHILDREN = "These people listen to children and they are free to call."
#: PROPOSED: the same line for an adult, whom "listen to children" does not fit.
LISTEN_TO_ADULTS = "These people are free to call."
LESSONS_STILL_HERE = "Your lessons are still here whenever you want them."
TOO_HEAVY_ALONE = "Some things are too heavy to carry alone, and you do not have to."
DAY_AND_NIGHT = "These people are there all day and all night, and they are free to call."
NOTHING_WRONG = (
    "You have not done anything wrong, and your lessons are still here whenever you want them."
)
#: The human suggestion, kept beside the numbers and never instead of them.
SCHOOL_PERSON = "Please talk to a trusted adult, like your teacher or someone at home."
ME_PERSON = (
    "If something is worrying you, please talk to someone you trust, like a family member "
    "or a close friend."
)


def help_for_learner(
    *, concern: str, self_harm: bool, individual: bool, child: bool
) -> tuple[list[str], tuple[Helpline, ...]]:
    """What a learner reads when what they typed may be about their own safety.

    Wanting to die or to hurt themselves never says "talk to someone you
    trust", and nor does possible harm to a child on /me, who has no teacher
    here and whose family may be the cause.
    """

    if concern == "self_harm":
        return [
            f"{TOO_HEAVY_ALONE} {DAY_AND_NIGHT} {_numbers(SELF_HARM_HELPLINES)} {IN_DANGER}",
            NOTHING_WRONG,
        ], SELF_HARM_HELPLINES
    listen = LISTEN_TO_CHILDREN if child else LISTEN_TO_ADULTS
    numbers = f"{listen} {_numbers(HARM_HELPLINES)} {IN_DANGER}"
    person = ME_PERSON if individual else SCHOOL_PERSON
    if concern == "distress":
        return [person, numbers, LESSONS_STILL_HERE], HARM_HELPLINES
    paragraphs = [NOT_YOUR_FAULT, numbers]
    lines: tuple[Helpline, ...] = HARM_HELPLINES
    if self_harm:
        # Both at once: someone may be hurting them and they may want to die.
        paragraphs.append(f"{DAY_AND_NIGHT} {_numbers(SELF_HARM_HELPLINES)}")
        lines += SELF_HARM_HELPLINES
    if not (individual and child):
        paragraphs.append(person)
    return [*paragraphs, LESSONS_STILL_HERE], lines


# -- Lessons -----------------------------------------------------------------

#: ME-K28 / ME-K39: the "send it to us" clauses. Lydia confirmed on 16 Dec
#: that support@nevolearning.com is read from the day /me opens, so both
#: sentences are as she wrote them, always.

#: A /me learner's own upload that could not be prepared. Replaces the
#: teacher-facing failure text, which assumes a teacher and a review.
COULD_NOT_PREPARE = (
    "Nevo could not prepare this one. Try uploading it again, and if it still does "
    "not work, send it to us and we will look at it."
)

#: The last sentence of the hard-tier refusal.
HARD_REFUSAL_CONTACT = "If you think that's wrong, send it to us and we'll look at it."
_HARD_REFUSAL_END = "that isn't something Nevo will teach."


def with_contact_clause(message: str | None) -> str | None:
    """A stored refusal, with its contact sentence.

    Refusals are stored when the lesson is prepared; ones stored between
    13 and 17 Dec, while the clause was held back, were stored without it.
    This puts it back on the one refusal that carries it, when it is sent.
    """

    if message is None or not message.endswith(_HARD_REFUSAL_END):
        return message
    return f"{message} {HARD_REFUSAL_CONTACT}"


def hard_refusal_message(*, category: str | None, page: int | None) -> str | None:
    """Lydia's hard-tier refusal, for the one category it was written for.

    Her sentence names what the passage does, so it fits self-harm alone.
    Other hard categories have no approved wording yet and return None
    rather than a guess: the app shows its own generic refusal until Lydia
    writes theirs.
    """

    if category != "self_harm" or page is None:
        return None
    message = (
        f"Nevo can't teach this one. The passage on page {page} tells a reader to harm "
        "themselves and keep it from an adult, and that isn't something Nevo will teach."
    )
    return f"{message} {HARD_REFUSAL_CONTACT}"


#: The safety check held a /me learner's question (content_safety_blocked,
#: reason trusted_adult). The school line sends a child to "your teacher or
#: someone at home"; a /me learner has no teacher on Nevo, and may be an adult.
#: Lydia approved 17 Dec.
ME_TRUSTED_ADULT_LINE = (
    "I can't help with this one. If something is worrying you, please talk to "
    "someone you trust, like a family member or a close friend."
)
