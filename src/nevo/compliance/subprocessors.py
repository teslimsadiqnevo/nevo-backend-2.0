"""The services that handle a school's data on Nevo's behalf (S96).

Kept in code so it changes in review, with the date each entry was last
checked. The list is drawn from the services the code actually calls.

Corrected 26 Dec 2026 (Lydia): the 19 Dec version put lesson files in London,
Resend only in Ireland, and Anthropic and OpenAI only in the United States.
Where a provider may process in many countries the entry says so, rather than
naming one. How each place was checked:

- Heroku: the app's own region. Render: the database host, Frankfurt, which
  also holds uploaded lesson files (upload_source_blobs).
- Supabase: the storage project's region. It holds no uploaded lesson file.
- Vercel: the region its live responses name.
- Anthropic: its data-residency documentation and a live response.
- OpenAI: a region is chosen only when a project is made, and only by
  organisations OpenAI has made eligible. Ours has none, so it is global
  (Lydia, who owns the account, 26 Dec).
- Resend: mail leaves from feedback-smtp.eu-west-1.amazonses.com (Ireland);
  its published terms store account data in the United States.
- Papertrail: the app's log drain is logs.collector.na-01.cloud.solarwinds.com,
  its North American collector, on Amazon addresses in the United States.
- Zoho: nevolearning.com's MX is mx.zoho.com, Zoho's US data centre.
- YarnGPT: api.yarngpt.ai is yarngpt-aks.westeurope.cloudapp.azure.com,
  Azure West Europe (the Netherlands).
- Paystack: its published notice stores data on AWS in Ireland.
- WhatsApp: Meta's own data centres, in North America and the EU.
- Google and Microsoft: wherever the school's own account is held, since
  Nevo reaches them only through the school's connection.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Literal

#: While it is "draft" the app shows no count and no review date.
REGISTER_STATUS: Literal["draft", "confirmed"] = "confirmed"

#: The headings of document 07: 4.1, 4.2, 4.3, and 4.4 for a school's own tools.
Group = Literal["running_nevo", "building_lessons", "contact_and_payment", "school_connected"]

#: The day a row was last read off the provider, as document 07 dates it (3.5).
READ_24_DEC = date(2026, 12, 24)
READ_26_DEC = date(2026, 12, 26)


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
    group: Group
    last_checked: date


SUBPROCESSORS: tuple[Subprocessor, ...] = (
    Subprocessor(
        "Heroku (Salesforce)",
        "Runs the Nevo service",
        "All data, while it is processed",
        "Dublin, Ireland",
        "always",
        "running_nevo",
        READ_24_DEC,
    ),
    # S142: the database is Render's, not Supabase's (/health reports
    # databaseProvider render, a Frankfurt host).
    Subprocessor(
        "Render",
        "The database",
        "All stored data, uploaded lesson files included",
        "Frankfurt, Germany",
        "always",
        "running_nevo",
        READ_24_DEC,
    ),
    Subprocessor(
        "Supabase",
        "File storage",
        "Narration audio, lesson pictures and written consent forms",
        "London, United Kingdom",
        "always",
        "running_nevo",
        READ_24_DEC,
    ),
    Subprocessor(
        "Vercel",
        "Serves the Nevo app at nevolearning.com; the app's requests to the "
        "service pass through it",
        "Everything the app sends and receives, in transit",
        "Requests in Dublin, Ireland; pages from Vercel's worldwide network",
        "always",
        "running_nevo",
        READ_24_DEC,
    ),
    Subprocessor(
        "Anthropic",
        "Reads lesson files and writes lesson content, answers Ask Nevo",
        "Lesson material, questions asked of Ask Nevo, and photos of written "
        "working, which are read and not stored",
        "Any country Anthropic operates in; stored in the United States",
        "always",
        "building_lessons",
        READ_24_DEC,
    ),
    Subprocessor(
        "OpenAI",
        "Draws lesson pictures",
        "Descriptions of lesson content; no learner data",
        "Any country it operates in",
        "always",
        "building_lessons",
        READ_26_DEC,
    ),
    Subprocessor(
        "YarnGPT",
        "Reads lessons aloud",
        "Lesson text; no learner data",
        "Netherlands (Azure West Europe)",
        "always",
        "building_lessons",
        READ_24_DEC,
    ),
    Subprocessor(
        "Resend",
        "Sends email",
        "Email addresses and the messages sent to them",
        "Sent from Ireland; stored in the United States",
        "always",
        "contact_and_payment",
        READ_24_DEC,
    ),
    Subprocessor(
        "Papertrail (SolarWinds)",
        "Keeps the service's technical logs",
        "Which pages were requested and when, internet addresses, and error details",
        "United States",
        "always",
        "running_nevo",
        READ_26_DEC,
    ),
    Subprocessor(
        "Zoho",
        "Mailboxes for nevolearning.com addresses, support@ included",
        "Emails a school or parent writes to Nevo, and Nevo's replies",
        "United States",
        "always",
        "contact_and_payment",
        READ_24_DEC,
    ),
    Subprocessor(
        "WhatsApp (Meta)",
        "The support number on Help and support",
        "Messages a school sends to that number",
        "Meta's data centres, North America and the EU",
        "always",
        "contact_and_payment",
        READ_24_DEC,
    ),
    Subprocessor(
        "Paystack",
        "Takes payment",
        "The school's billing contact and payment details",
        "Ireland (AWS)",
        "always",
        "contact_and_payment",
        READ_24_DEC,
    ),
    Subprocessor(
        "Google",
        "School sign-in, Classroom rosters and Drive files",
        "Staff and learner names and emails a school syncs; files a teacher picks",
        "Where the school's own Google account is held",
        "when_connected",
        "school_connected",
        READ_24_DEC,
    ),
    Subprocessor(
        "Microsoft",
        "School sign-in, rosters and OneDrive files",
        "Staff and learner names and emails a school syncs; files a teacher picks",
        "Where the school's own Microsoft account is held",
        "when_connected",
        "school_connected",
        READ_24_DEC,
    ),
)

LAST_REVIEWED = max(item.last_checked for item in SUBPROCESSORS)
