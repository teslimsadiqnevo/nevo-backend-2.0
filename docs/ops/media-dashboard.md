# Operating the media dashboard

The staff dashboard opens at `/ops/dashboard`, which redirects to
`/api/ops/media-usage/view/operations-overview`. The original media usage report
remains at `/api/ops/media-usage/view`, labelled **Media usage** in navigation.
The dashboard requires the ops
key via Basic authentication (`ops`) or `X-Nevo-Ops-Key`. It serves no learner
identities and never embeds the key in the page. A small self-hosted script adds
section tabs and local table controls; reports remain readable without JavaScript.
No report data is sent by these controls. Filter buttons open a side drawer,
Export opens a dialog, and column selection opens a table-specific dialog.
Escape or Close dismisses the active surface and returns focus to its button.
Methods and source-cutoff information use a supporting drawer; detailed evidence
tables expand within their report.

## Finding information

Start with the selected product's three headline figures and preparation chart.
Choose another product to inspect its evidence. Use **Compare products** for the
full cross-product tables, and **About this snapshot** for source availability,
cutoffs and interpretation. A missing-source warning stays visible on the overview.

The sidebar keeps five main destinations visible. **All reports** opens the other
existing tools. Dense report sections expand on demand; a section containing a
critical check stays open. Choose a section for the question you are investigating. Charts compare the existing reportable aggregates; unavailable or
withheld evidence stays unknown. Expand the detailed evidence when you need the
underlying tables, definitions, or observation windows.

Tables with more than eight loaded rows include search, category filters where
useful, sortable columns, column visibility, and pagination. These controls work
on the rows already loaded; they do not change report totals or exports. Use
**Change filters** to change the server report period or cohort. Captured term
JSON and Markdown always preserve the complete original capture.

## Read System health in this order

1. **Overview:** the assessment, flagged/critical/evidence-gap counts and the
   three highest-priority checks. **All flagged checks** opens the complete list
   when more checks are flagged. Each check includes a suggested next step. This is a summary of observed checks,
   not an end-to-end availability guarantee.
2. **Services:** distinguish API/schema observations from configuration checks.
   Configured means settings exist; it does not mean the service accepted a call.
   Paystack test mode is explicit. No money is moved by this dashboard.
3. **Providers — latest observations:** the shared database ledger includes runs completed by
   workers. Read both the timestamp and the outcome. Evidence older than 24 hours
   is stale. Cache reuse can succeed without contacting a generation provider.
   Local process observations are the fallback when shared observations are absent.
4. **Providers — provider failures:** the last 24 hours, grouped by provider, medium, and step.
   A step flags at least 10 calls and at least 25% unexpected failures. YarnGPT
   HTTP 402 is an expected free-tier limit, excluded from unexpected failures.
   HTTP 401, HTTP 422, rate limits, and transport errors remain visible.
5. **Work queue:** jobs grouped by media and stage; queued work older than
   15 minutes or processing with expired/missing leases needs inspection.
   Awaiting review is a human approval stage. Shared activity is evidence of
   worker progress, not a heartbeat or proof the worker is currently alive.
6. **Build:** verify the responding commit, process role,
   schema revisions, database host and storage destination. Process start time
   is labelled honestly. Render database plus Supabase storage can intentionally
   have different project identities; the expected storage project is checked
   separately.

Refresh performs read-only database checks, with a five-second timeout for shared
media evidence. It sends no paid provider probes. If a read fails, it displays an
explicit evidence gap and an exception class, never a connection string.
Alerts are shown on the page; no email, Slack, or scheduled notification is set up.

Use **Diagnose** for symptom-specific first checks and recovery evidence.
**About these checks** explains the observation limits.

Product report summaries show one product at a time; selecting a product carries
across sections on that page. Detailed tables and exports retain all loaded
products. Server filters determine the loaded scope. **Save capture** opens the
term report downloads.

## Accounting tools

- **Overview:** equal-length previous-period comparison, including a calls tile,
  spend by currency and a warning when tracking does not cover the comparison.
- **Lesson costs:** media usage and costs grouped by lesson ID. Older events
  without an ID are shown as unattributed. Deleted lessons retain recorded spend.
- **CSV:** authenticated downloads of the record groups, UTC daily totals and
  lesson totals for the selected period. Records are the existing grouped report,
  not raw provider payloads. Currency maps stay separate; potentially executable
  spreadsheet cells are prefixed with an apostrophe.
- **Invoice comparison:** enter provider, currency, period and invoice/net top-up
  amount. It shows actual minus estimate without persisting inputs or modifying
  recorded prices. Tax, unused credit, outside usage and missing data can explain
  differences. An absent estimate cannot produce a variance.
- **Narration rate:** the existing closed-cycle calculator determines an effective
  rate only after its reconciliation confirmations.
- **Audio:** exact credits observed in terminal YarnGPT job-status responses,
  deduplicated by job independently of synthesis charges. Historical jobs without
  observations stay unknown. Direct audio responses without job credit metadata
  cannot provide exact credits. Exact credits do not rewrite estimated money.

The JSON report remains backward compatible. Additions include `lessons`,
`chargedCredits`, `jobsWithExactCredits`, and `unpricedUnresolved`. No database
migration is needed: numeric credit observations use the existing usage JSONB.
Recorded pricing stays immutable; repricing remains a separately labelled value.

## Useful next instrumentation

For broader diagnosis beyond existing media evidence, the most useful additions
are endpoint error rates and p95 latency, heartbeats for every worker process,
queue throughput and age trends, and a deploy/event timeline with request IDs
that link to existing logs. Synthetic storage/email/payment checks should be
explicitly scoped and designed separately from this read-only page.
