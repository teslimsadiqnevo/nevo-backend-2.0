# /me learner dashboard

The individual learner's signed-in surface: Home, Lessons, Progress, the
plan and checkout, and calibration. Built to the screens in
`nevo-design/nevo-design-outputs/Individual Learner/` (19, 20, 22, 52, 53,
54, 55, 55b, 56, 57, 58) and to Lydia's approved copy in
`docs/me/Nevo_Me_Copy_24Nov.md`.

```bash
npm --prefix frontend install
```

```bash
npm --prefix frontend run dev
```

## Two modes

**Scenario.** Open <http://127.0.0.1:5173/scenarios> and pick one. Each
named scenario opens the dashboard in exactly that state (an under-18 learner
past fourteen days, the allowance used while a payment is confirming, every
mastery level at every state, and so on), held in the browser tab. Nothing in
scenario mode reaches the network, a guardian or a payment; a test enforces
it. Any screen can be linked to in a state: `/me/plan?scenario=payment-confirming`.

**Live.** `/sign-in` with a real /me account. Requests go through Vite's
`/api` proxy to `NEVO_API` (default `http://127.0.0.1:8000`, a local
backend). Pointing it at production works, but production's Paystack key is
live, so the tiers screen there charges real money.

## The scenario viewer

A scenarios-only build, routed in memory and packed into one page with
nothing behind it, so Lydia can open every state without a backend:

```bash
npm --prefix frontend run build:viewer
```

It writes `frontend/dist-viewer/viewer.html`, published as the private
claude.ai Artifact "Nevo Me Scenarios". No sign-in and no live mode exist
in that build.

## Where things are

- `src/copy.ts`: every learner-facing string, verbatim. Wording nobody has
  approved is drawn as a copy hole (the flat pill bar from the design
  standard), never guessed. Search the running app for holes with
  `document.querySelectorAll('[data-copy-hole]')`.
- `src/state/derive.ts`: what each surface decides to show, as pure
  functions. The tests assert these decisions, not pixels.
- `src/scenarios/index.ts`: the named scenarios, built from the axes in the
  scenario-harness spec (section 3) plus its hand-written interactions
  (section 4). Every ruling that creates a state should add one here.
- `src/api/types.ts`: the backend's response shapes, with the source file
  named above each block.

```bash
npm --prefix frontend test
```
