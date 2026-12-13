"""The services that handle a school's data on Nevo's behalf (S96).

Kept in code so it changes in review, with the date each entry was last
checked. The list is drawn from the services the code actually calls.

REGISTER_STATUS stays "draft" until Teslim confirms each entry's region and
what it receives. Only regions the code itself proves are filled in; the
rest are None, and the Compliance page should say "to be confirmed" rather
than guess.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Literal

REGISTER_STATUS: Literal["draft", "confirmed"] = "draft"
LAST_REVIEWED = date(2026, 12, 13)


@dataclass(frozen=True, slots=True)
class Subprocessor:
    name: str
    purpose: str
    #: What of a school's data it receives.
    data: str
    #: Where it processes it; None until confirmed.
    region: str | None
    #: Always: every school's data. When_connected: only a school that turns
    #: the connection on.
    applies: Literal["always", "when_connected"]


SUBPROCESSORS: tuple[Subprocessor, ...] = (
    Subprocessor(
        "Heroku (Salesforce)",
        "Runs the Nevo service",
        "All data, while it is processed",
        "EU",
        "always",
    ),
    Subprocessor(
        "Supabase",
        "Database and file storage",
        "All stored data, lesson files and generated media",
        "eu-west-2 (London)",
        "always",
    ),
    Subprocessor(
        "Anthropic",
        "Reads lesson files and writes lesson content, answers Ask Nevo",
        "Lesson material, and questions asked of Ask Nevo",
        None,
        "always",
    ),
    Subprocessor(
        "OpenAI",
        "Draws lesson pictures",
        "Descriptions of lesson content; no learner data",
        None,
        "always",
    ),
    Subprocessor(
        "YarnGPT",
        "Reads lessons aloud",
        "Lesson text; no learner data",
        None,
        "always",
    ),
    Subprocessor(
        "Resend",
        "Sends email",
        "Email addresses and the messages sent to them",
        None,
        "always",
    ),
    Subprocessor(
        "Paystack",
        "Takes payment",
        "The school's billing contact and payment details",
        None,
        "always",
    ),
    Subprocessor(
        "Google",
        "School sign-in, Classroom rosters and Drive files",
        "Staff and learner names and emails a school syncs; files a teacher picks",
        None,
        "when_connected",
    ),
    Subprocessor(
        "Microsoft",
        "School sign-in, rosters and OneDrive files",
        "Staff and learner names and emails a school syncs; files a teacher picks",
        None,
        "when_connected",
    ),
)
