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


# -- Lessons -----------------------------------------------------------------

#: ME-K28, Lydia's M31: the "send it to us" clauses stay only while
#: support@nevolearning.com is read. Off until it is; turning this on puts
#: both sentences back exactly as she wrote them.
CONTACT_CLAUSE_ON = False

#: A /me learner's own upload that could not be prepared. Replaces the
#: teacher-facing failure text, which assumes a teacher and a review.
COULD_NOT_PREPARE_WITH_CONTACT = (
    "Nevo could not prepare this one. Try uploading it again, and if it still does "
    "not work, send it to us and we will look at it."
)
COULD_NOT_PREPARE_WITHOUT_CONTACT = "Nevo could not prepare this one. Try uploading it again."
COULD_NOT_PREPARE = (
    COULD_NOT_PREPARE_WITH_CONTACT if CONTACT_CLAUSE_ON else COULD_NOT_PREPARE_WITHOUT_CONTACT
)

#: The last sentence of the hard-tier refusal, kept apart so it can go.
HARD_REFUSAL_CONTACT = "If you think that's wrong, send it to us and we'll look at it."


def without_contact_clause(message: str | None) -> str | None:
    """ME-K28: a stored refusal, as it reads with the switch as it is now.

    Refusals are stored when the lesson is prepared, so one stored while the
    clause was on still carries it; this takes it off at the time it is sent.
    """

    if message is None or CONTACT_CLAUSE_ON:
        return message
    return message.removesuffix(" " + HARD_REFUSAL_CONTACT).removesuffix(HARD_REFUSAL_CONTACT)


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
    return f"{message} {HARD_REFUSAL_CONTACT}" if CONTACT_CLAUSE_ON else message


#: The safety check held a /me learner's question (content_safety_blocked,
#: reason trusted_adult). The school line sends a child to "your teacher or
#: someone at home"; a /me learner has no teacher on Nevo, and may be an adult.
#: DRAFT, 17 Dec, for Lydia. Off until she approves it: while off, /me gets
#: the school line unchanged.
ME_TRUSTED_ADULT_ON = False
ME_TRUSTED_ADULT_LINE = (
    "I can't help with this one. If something is worrying you, please talk to "
    "someone you trust, like a family member or a close friend."
)
