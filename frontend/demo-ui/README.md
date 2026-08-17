# Personal Action Agent — Interview Demo UI

A polished, mock-first local frontend demonstrating the Personal Action Agent
concept. Built for a technical interview, not for production.

**Core principle:** internal model is rich, external UI is simple. AI
maintains persistent operational Actions inferred from communication
evidence; the human remains authoritative and can correct the status.

## Run it

```bash
cd frontend/demo-ui
npm install
npm run dev        # http://localhost:5173
```

| Command | Purpose |
|---|---|
| `npm run dev` | Local dev server with HMR |
| `npm run build` | Typecheck (`tsc --noEmit`) + production build to `dist/` |
| `npm run preview` | Serve the production build locally |
| `npm test` | Vitest unit + render + DOM interaction tests |
| `npm run typecheck` | TypeScript check only |

Node >= 20.19 recommended (Vite 7 requirement).

## Full-stack mode (real H4 backend)

The demo connects to the canonical H4 backend through a thin local API
(`backend/app/api/`). Two terminals:

**Terminal A — backend + seeded store:**

```bash
# from the repository root (feature/personal-action-fullstack-demo)
PYTHONPATH=backend/app python -m api.seed_demo_actions --reset   # one-time seed (synthetic)
PYTHONPATH=backend/app python -m api.personal_action_api        # http://127.0.0.1:8765
```

**Terminal B — frontend:**

```bash
cd frontend/demo-ui
npm run dev        # http://localhost:5173
```

Vite proxies `/api` to `http://127.0.0.1:8765`, so the UI talks to the real
persisted Action store. No Gmail/model calls happen during the demo.

### Data source mode

| `VITE_ACTION_SOURCE` | Behavior |
|---|---|
| `api` (default) | `ApiActionDataSource` → real backend (honest error if the API is down; no silent mock fallback) |
| `mock` | `MockActionDataSource` → local fixtures (interview fallback) |

Set it in `.env.local` (`VITE_ACTION_SOURCE=mock`) or on the command line.

### Real-data semantics

- **Recommended** is a deterministic near-deadline projection (active +
  deadline within 3 days) — the backend has no attention engine yet. It is
  NOT a lifecycle state.
- **Rationale** is derived deterministically from the H4 lifecycle semantics.
- **Done / Cancelled** are persisted human corrections through the backend
  application boundary (origin=USER, append-only ActionEvent). **Needs You /
  Waiting are not persisted in API mode** — the H4 human-correction surface
  exposes only complete/cancel, so those options are disabled in the status
  control.
- **Evidence** is provenance: compact sender/subject/timestamp references,
  with bounded body excerpts shown only inside the detail disclosure.

## UX structure (two levels)

**Level 1 — Unified Action List (one screen, no category navigation).**
All primary sections render together:

- **Recommended** — a small agent attention projection (approaching
  deadline, material risk, long waiting duration, likely-to-be-forgotten
  obligations, or other signals). It is NOT a lifecycle state: an Action can
  be Recommended AND Needs You, or Recommended AND Waiting. Hidden when there
  are no recommendations.
- **Needs You**
- **Waiting**
- **Completed** — secondary, collapsed by default; contains Done and
  Cancelled Actions.

When an Action's lifecycle changes (Waiting → Needs You, or → Done), the row
moves between visible sections on the same screen immediately.

**Level 2 — Action Detail.** Progressive disclosure, in priority order:
deadline/risk → title → status → *What needs to happen* → *Why this is here*
→ *Source* → *History* → *Evidence*. History and raw evidence are collapsed
by default. The Source block shows a compact reference (party · date,
subject, "View email →") with a clearly-marked mock preview; a future backend
can link it to the original Gmail/Outlook conversation.

## Row interactions — three distinct targets

Each Action row has THREE separate, non-overlapping click targets:

| Target | Interaction |
|---|---|
| LEFT — completion circle | `○` → click → `✓`: immediately marks the Action Done and moves it to Completed (subtle fade; circle turns green). Clicking `✓` un-completes it. |
| CENTER — title/body | Opens the Action Detail. |
| RIGHT — status control | Manual lifecycle correction: Needs You / Waiting / Done / Cancelled. |

The status control and completion circle can never accidentally open the
detail view (the row itself is not clickable).

## Status model (local user correction)

User-facing vocabulary: **Needs You / Waiting / Done / Cancelled**, mapped to
the domain statuses `needs_user_action` / `waiting_for_other_party` /
`completed` / `cancelled`. Changing the status is **local frontend state
only** — nothing is persisted and no backend is implied. It demonstrates:
AI maintains, human corrects.

## Data boundary (why the UI is contract-driven)

UI components never see backend objects. They consume:

- **`ActionView` / `EvidenceView`** — frontend-facing contracts in
  `src/domain/actionView.ts`.
- **`ActionDataSource`** — the repository boundary
  (`listActiveActions(): Promise<ActionView[]>`).
- **`MockActionDataSource`** — local synthetic fixtures today; a future
  `ApiActionDataSource` (`GET /api/actions`) replaces it with zero
  component changes, because `App` receives the source through props.

## Semantic colors

Restrained, mostly-neutral palette. Color is used only for small labels,
section accents, dots, and deadline/risk text — never for whole rows:

| Meaning | Color |
|---|---|
| Recommended | violet |
| Needs You | amber |
| Waiting | blue |
| Done | green |
| Cancelled | neutral gray |
| Urgent deadline / material risk | red (reserved for real urgency — never Cancelled) |

## Demo fixtures

Five synthetic, anonymized Actions following validated product patterns
(cloud workspace deletion risk, backup/sync risk, light repair, room-lock
password, ceiling repair). No real private email text, names, addresses,
credentials, or IDs. Timestamps are relative to "now" so the demo always
reads as live.

## Architecture notes

- Plain CSS (`src/styles.css`) — quiet, minimal, list-first, conceptually
  inspired by Apple Reminders/Notes-style interaction (no assets copied).
- No router, no state library — a small typed view state in `App`
  (board ↔ detail) plus `StatusOverrides` for local corrections.
- Pure helpers in `src/domain/categories.ts` (`boardSections`, Upcoming
  projection) and `src/lib/status.ts` (labels, effective status) are
  unit-tested directly.
- `src/tests/`: data-source contract tests, render tests for both levels,
  and jsdom interaction tests (completion circle, title → detail, status
  control non-overlap, same-screen section movement).