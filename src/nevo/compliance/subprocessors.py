"""The services that handle a school's data on Nevo's behalf (S96).

Kept in code so it changes in review, with the date each entry was last
checked. The list is drawn from the services the code actually calls.

Confirmed 19 Dec 2026 (S142). How each region was checked:

- Resend: the sending domain's bounce record is
  feedback-smtp.eu-west-1.amazonses.com, so mail goes out from Ireland.
- Zoho: nevolearning.com's MX is mx.zoho.com, Zoho's US data centre.
- YarnGPT: api.yarngpt.ai is yarngpt-aks.westeurope.cloudapp.azure.com,
  Azure West Europe (the Netherlands).
- Anthropic and OpenAI: production calls their default API addresses (no
  base-URL override on nevo-backend-eu), which process in the United States.
- Paystack: its published notice stores data on AWS in Ireland.
- WhatsApp: Meta's own data centres, in North America and the EU.
- Google and Microsoft: wherever the school's own account is held, since
  Nevo reaches them only through the school's connection.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Literal

REGISTER_STATUS: Literal["draft", "confirmed"] = "confirmed"
LAST_REVIEWED = date(2026, 12, 19)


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
        "EU (Dublin)",
        "always",
    ),
    # S142: the database is Render's, not Supabase's (/health reports
    # databaseProvider render, a Frankfurt host).
    Subprocessor(
        "Render",
        "The database",
        "All stored data",
        "Frankfurt",
        "always",
    ),
    Subprocessor(
        "Supabase",
        "File storage",
        "Lesson files and generated media",
        "eu-west-2 (London)",
        "always",
    ),
    Subprocessor(
        "Vercel",
        "Serves the Nevo app at nevolearning.com; the app's requests to the "
        "service pass through it",
        "Everything the app sends and receives, in transit",
        "Dublin (dub1), behind a London edge",
        "always",
    ),
    Subprocessor(
        "Anthropic",
        "Reads lesson files and writes lesson content, answers Ask Nevo",
        "Lesson material, and questions asked of Ask Nevo",
        "United States",
        "always",
    ),
    Subprocessor(
        "OpenAI",
        "Draws lesson pictures",
        "Descriptions of lesson content; no learner data",
        "United States",
        "always",
    ),
    Subprocessor(
        "YarnGPT",
        "Reads lessons aloud",
        "Lesson text; no learner data",
        "Netherlands (Azure West Europe)",
        "always",
    ),
    Subprocessor(
        "Resend",
        "Sends email",
        "Email addresses and the messages sent to them",
        "Ireland (eu-west-1)",
        "always",
    ),
    Subprocessor(
        "Zoho",
        "Mailboxes for nevolearning.com addresses, support@ included",
        "Emails a school or parent writes to Nevo, and Nevo's replies",
        "United States",
        "always",
    ),
    Subprocessor(
        "WhatsApp (Meta)",
        "The support number on Help and support",
        "Messages a school sends to that number",
        "Meta's data centres, North America and the EU",
        "always",
    ),
    Subprocessor(
        "Paystack",
        "Takes payment",
        "The school's billing contact and payment details",
        "Ireland (AWS)",
        "always",
    ),
    Subprocessor(
        "Google",
        "School sign-in, Classroom rosters and Drive files",
        "Staff and learner names and emails a school syncs; files a teacher picks",
        "Where the school's own Google account is held",
        "when_connected",
    ),
    Subprocessor(
        "Microsoft",
        "School sign-in, rosters and OneDrive files",
        "Staff and learner names and emails a school syncs; files a teacher picks",
        "Where the school's own Microsoft account is held",
        "when_connected",
    ),
)
