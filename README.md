# Personal Action Agent

Your inbox already contains many of your commitments. Personal Action Agent
turns email conversations into a living view of what needs your attention, what
you are waiting on, what deadlines are approaching, and what has been resolved.

This is not just an email summarizer or a chatbot over Gmail. Its central idea
is persistent operational state:

```text
Traditional email AI:       email -> summary or answer

Personal Action Agent:      conversation evidence
                                  -> durable Action
                                  -> state changes as new evidence arrives
```

## Why this exists

An email thread is often the record of an unfinished real-world process: an
interview to schedule, a document to submit, a repair to follow up on, or a
reply to wait for. A one-time label or summary loses the thread's history and
does not tell you what is true now.

Personal Action Agent treats related messages as evidence for a durable Action.
The Action has a current lifecycle state, a resolution condition, supporting
evidence, and a history of important changes. That makes the system useful for
understanding not only *what a message says*, but *what still needs to happen*.

## How it works

Consider a scheduling thread:

```text
Recruiter: "Can you send your availability for next week?"
    -> Action: Schedule interview
       State: Needs You

You reply with availability
    -> State: Waiting
       The next step belongs to the recruiter.

Recruiter confirms Tuesday at 2 PM
    -> Action: resolved / scheduled
```

The current demo presents this as an assistant-centered workspace with a
visible Action state rail. It brings together:

- Needs You and Waiting views, with Completed kept as a secondary view.
- Recommended items for attention signals such as an approaching deadline;
  deadlines also appear on Action rows and details.
- Queryable Actions through the local API and the existing personal-agent
  command surface.
- Action detail with the next resolution condition, rationale, source evidence,
  deadline or waiting information, and an expandable history timeline.

## The core model

### Conversation

Related inbound and outbound messages are grouped as one ongoing communication
history rather than treated as isolated emails.

### Action

A durable real-world process or commitment extracted from that Conversation.
Examples include scheduling an interview, submitting a required document,
resolving a maintenance request, or waiting for someone else's response.

An Action currently has one of four lifecycle states:

- Needs user action
- Waiting for another party
- Completed
- Cancelled

### ActionEvent

Every important Action change is recorded as history. Previous state,
resulting state, provenance, and supporting evidence are retained instead of
silently overwriting what happened before.

## What it does today

- Ingests Gmail messages and normalizes them into provider-neutral email
  evidence, including inbound/outbound direction and reply metadata.
- Groups related messages into Conversations and can selectively hydrate a
  tracked conversation when the provider supports fetching its history.
- Maintains persistent Actions in SQLite with lifecycle state, due dates, and
  supporting evidence.
- Records append-only ActionEvent history and provenance for Action changes.
- Exposes a local HTTP API for Action lists, detail views, and explicit
  complete/cancel commands.
- Provides a React/Vite Assistant UI with mock-data mode and API-backed mode.
- Includes structured provider adapters for OpenAI, Kimi, and Gemini, with
  local response validation and safe failure handling.
- Includes offline tests and evaluation tooling built around synthetic or
  controlled evidence.

The current implementation does not include Calendar or other calendar-source
integration, autonomous email sending, production multi-user deployment, or a
general-purpose attention engine. The demo's Recommended view is a small,
deterministic near-deadline projection rather than a complete ranking system.

## System design

Inbound and outbound Gmail evidence feed the same Conversation model:

```mermaid
flowchart TD
    G[Gmail messages] --> N[Provider-neutral normalization]
    N --> C[Conversations]
    C --> H[Optional conversation hydration]
    H --> I[Semantic interpretation]
    I --> P[Deterministic Action policy]
    P --> A[Actions + ActionEvent history]
    A --> API[Local Action API]
    API --> UI[Assistant React UI]
```

## Trust and state management

The LLM interprets messy communication, but it does not directly mutate
persistent state:

```text
Conversation evidence
        |
        v
LLM interprets semantic facts
        |
        v
Deterministic application policy validates the recommendation
        |
        v
Action / ActionEvent state is updated
```

This boundary matters because durable state needs deterministic lifecycle rules,
identity handling, idempotency, and auditability. Model output is advisory;
application policy decides whether a recommendation is in scope, supported by
evidence, and valid for the current Action lifecycle. Explicit user complete
and cancel commands are recorded as user-originated history.

## Demo

The easiest path is the mock-data demo. Mock mode remains credential-free and
model-free: it needs no Gmail credentials, model keys, or private database.

### Mock mode

From PowerShell:

```powershell
cd frontend/demo-ui
npm install
$env:VITE_ACTION_SOURCE = "mock"
npm run dev
```

Open the local URL printed by Vite, normally `http://localhost:5173`.
The fixtures are synthetic and anonymized. Node 20.19 or newer is recommended
for the current Vite toolchain.

### API-backed mode

This mode uses a synthetic SQLite store and the real local API boundary.
Deterministic slash commands do not call an LLM. Configured natural-language
Assistant queries use GPT through the LangGraph runtime. Gmail credentials are
not required merely to run the mock demo.

Terminal 1, from the repository root:

```powershell
$env:PYTHONPATH = "backend/app"
python -m api.seed_demo_actions --reset
python -m api.personal_action_api
```

Terminal 2:

```powershell
cd frontend/demo-ui
npm install
$env:VITE_ACTION_SOURCE = "api"
npm run dev
```

The API listens on `http://127.0.0.1:8765`, and the Vite dev server proxies
`/api` requests to it. In API mode, listing and detail reads come from the
persistent store; Done and Cancelled are explicit persisted user commands.

### Tests

Backend offline tests, from the repository root:

```powershell
python -m unittest discover -s backend/tests -q
```

Frontend tests and a production build:

```powershell
cd frontend/demo-ui
npm test
npm run build
```

These commands use synthetic fixtures, fake provider clients, and temporary
databases. They do not make live Gmail or model-provider calls.

## Repository structure

```text
backend/app/              Domain models, services, persistence, connectors, API
backend/tests/             Offline unit and integration tests
backend/data/              Synthetic fixtures and public-safe sample data
frontend/demo-ui/          React demo, mock data source, and API data source
docs/                      Engineering notes and evaluation methodology
```

## Evaluation and reliability

The project is developed with offline regression tests, human-reviewed
real-email evaluation, controlled model/evidence experiments, and explicit
safety boundaries between model output and state mutation. Private Gmail
bodies, credentials, and local evaluation snapshots are not tracked in the
repository.

## Current status and what's next

Current:

- Persistent email-derived Actions and ActionEvent history.
- Lifecycle tracking for Needs You, Waiting, Completed, and Cancelled.
- Local Assistant UI with mock-data and API-backed demo paths.
- Gmail normalization, Conversation evidence, deadlines, and explicit user
  complete/cancel controls.

Exploring next:

- Calendar as another evidence source.
- Cross-source Action reconciliation.
- Proactive notifications.
- Retrieval only if growing Action history creates a real retrieval need.

Known limitations are intentional: Action identity is currently scoped to one
Conversation, semantic edge cases are not all solved, and this repository is a
local engineering project rather than a production deployment.

## Privacy

Never commit API keys, OAuth tokens, credentials, local `.env` files, private
provider authentication state, canonical SQLite data, real Gmail messages, or
private evaluation snapshots. Inspect `git diff` and staged files before
publishing changes.
