# H4B1 — Action Domain Contract v1

Status: frozen provider-neutral vocabulary for H4B1. This document describes
domain contracts only. It does not add a database schema, migration,
repository, runtime integration, model call, or user-facing command.

The implementation is [`backend/app/models/action.py`](../backend/app/models/action.py).

## Domain boundary

An **Action** is a durable, user-relevant operational process with a specific
goal or resolution condition, supported by conversation evidence and
maintained over time.

The concepts remain separate:

| Concept | Meaning | H4B1 relationship |
| --- | --- | --- |
| Email | Normalized source message evidence | Evidence may be referenced by an Action or ActionEvent; it is not an Action. |
| Conversation | Internal grouping of related messages | One Action belongs to exactly one internal Conversation in H4 MVP. |
| Classification | Message-level model interpretation | `requires_action` can support a recommendation; it is not an Action or authorization. |
| Tracking | Conversation-level monitoring intent | `tracking_goal` explains why a Conversation remains observed; it is not an Action key or goal. |
| Action | Mutable operational projection | Owns a separate opaque identity and lifecycle history. |

One Conversation may support many Actions, including multiple active Actions.
Cross-conversation Actions are deferred. Action identity is an
application-generated opaque `ActionId`; an email ID, provider thread ID,
Conversation ID alone, title, summary, description, or `tracking_goal` is not
an Action identity.

`requires_action=True` is evidence interpretation. It may contribute to a
creation recommendation, but it does not imply persistence. A conversation may
maintain or identify an Action even when one particular message has
`requires_action=False`.

## Current projection

`Action` in `models.action` contains:

```text
action_id: ActionId                 # opaque application identity
conversation_id: ConversationId     # exactly one internal Conversation
lifecycle_state: ActionLifecycleState
goal: str                           # operational goal
resolution_description: str | None
due_at: date | datetime | None      # orthogonal to lifecycle
created_at: datetime
updated_at: datetime
supporting_evidence: tuple[EvidenceReference, ...]
```

The type is immutable as a domain value: a new current projection is produced
when policy authorizes a change. `Action` is not a persistence row contract.
Timestamps are timezone-aware and normalized to UTC. `due_at` is an optional
attribute and must never be represented as a lifecycle state. Date-only
evidence remains a date; exact datetime evidence remains a timezone-aware
datetime normalized to UTC. Missing time precision is never invented.

## Lifecycle vocabulary and structural graph

The only H4 MVP states are:

* `needs_user_action` — current responsibility requires meaningful user
  attention/action.
* `waiting_for_other_party` — the Action remains active, but no current user
  response/action is required; progress awaits another party or external
  outcome.
* `completed` — the resolution condition is satisfied or the operational
  process reached its natural terminal outcome. This does not imply a
  favorable outcome; a recruiting process can complete because the employer
  declined the candidate.
* `cancelled` — the Action was deliberately terminated before its normal
  resolution condition was reached.

The structural helper `is_transition_structurally_allowed` supports:

```text
needs_user_action        ↔ waiting_for_other_party
needs_user_action        → completed
waiting_for_other_party  → completed
needs_user_action        → cancelled
waiting_for_other_party  → cancelled
```

Same-state evaluation is an idempotent no-op. `completed` and `cancelled`
cannot automatically reactivate in H4 MVP. Cancelling one Action does not
suppress future Action creation in the same Conversation. New evidence after a
terminal Action normally produces a recommendation for a new Action. Explicit
future reopen semantics are not encoded here. This helper describes structure
only; it does not decide whether evidence is sufficient.

Multiple active Actions are matched through semantic recommendation plus
structural validation. No confident match means no automatic mutation. The
ordering of multiple active Actions is an orthogonal projection/policy concern,
not lifecycle state.

`follow_up_due`, `scheduled`, `urgent`, `important`, priority,
confidence, tracking status, and similar concepts remain separate policy or
projection dimensions.

## Recommendation and policy boundary

`TransitionRecommendation` is the model/interpretation-side advisory
boundary. It contains a recommendation ID, structured `ActionProvenance`,
supporting evidence references, optional confidence, an optional due-date
update, and one of exactly three kinds:

| Kind | Target | Proposed state | Meaning |
| --- | --- | --- | --- |
| `existing_action` | Required opaque `ActionId` | Required | Evaluate a transition/update against an existing Action. |
| `new_action` | Must be absent | Required | Recommend creation without fabricating an Action ID. |
| `no_confident_match` | Must be absent | Must be absent | No confident Action match; no mutation is implied. |

The recommendation performs no persistence and does not authorize a state
change. A confidence value, when supplied, is a number from 0 through 1 and is
never a lifecycle state.

`PolicyDecision` is the pure-policy result consumed by H4B5. It carries:

```text
decision: allow | reject | defer
operation: create | transition | update_due_date | no_mutation
mutation_authorized: bool
provenance: ActionProvenance
origin: ActionOrigin
recommendation_id: str | None
supporting_evidence: tuple[EvidenceReference, ...]
due_date_update: DueDateUpdate | None
```

An `allow` decision must authorize a concrete create, transition, or
due-date operation. `reject` and `defer` cannot authorize mutation. The
operation contains the target Action when one exists and the accepted
resulting state when relevant; `PolicyDecision.accepted_state` exposes that
state only for an authorized operation. `PolicyDecision` is not a repository
command and never writes state.

The required pipeline is:

```text
Conversation Evidence
        ↓
TransitionRecommendation
        ↓
H4B4 pure policy
        ↓
PolicyDecision
        ↓
H4B5 orchestration
        ↓
H4B3 repository
        ↓
Action + ActionEvent
```

## Events and provenance

`Action` and `ActionEvent` are distinct. `ActionEvent` is an immutable
semantic history record and can represent:

* event identity and Action/Conversation identity;
* event category (`created`, `state_transitioned`,
  `due_date_updated`, `user_override`, or
  `recommendation_recorded`);
* occurrence timestamp;
* previous and resulting lifecycle state when applicable;
* provider-neutral origin;
* supporting evidence references;
* structured `ActionProvenance` (`reason`, optional `reason_code`, and
  string metadata);
* an optional due-date update.

The explanation of a transition must not exist solely in mutable `Action`
fields. Evidence references point back to source/derived evidence; event
objects do not copy raw provider payloads or message bodies.

The frozen origin vocabulary is:

* `user` — explicit human authority or action;
* `model_plus_application_policy` — interpretation combined with application
  policy context; this is not provider identity;
* `system_or_migration` — deterministic system operation or migration.

Provider/model details may be carried as optional provenance metadata later;
Gmail, OpenAI, and similar providers are not core origin enum members.

## Hydration completeness input

`HydrationCompletenessInput` is the smallest provider-neutral policy input
for evidence completeness:

```text
complete: bool | None
chronology_complete: bool | None
skipped_evidence_count: int | None
observed_at: datetime | None
```

`None` means unknown. `complete=False` does not block all Action
reasoning: explicit positive evidence may still justify `needs_user_action`,
and explicit user mutations are not blocked solely by incomplete provider
hydration.

Automatic transitions that depend on absence/order of evidence require stronger
completeness information. In particular, moving
`needs_user_action → waiting_for_other_party` may require complete
chronology, and `active → completed` receives the strongest completeness
requirement. Exact evidence-sufficiency rules for automatic completion are an
H4B4 policy implementation detail, not an H4 domain-design decision. H4B1
defines the vocabulary only; H4B2 owns durable completeness state and H4B4
evaluates it.

## User authority input

`UserOverride` is a minimal policy input, not a UX or persistence system. It
can express:

* `mark_completed` for an explicit Action completion;
* `cancel_action` for explicit cancellation;
* `dismiss_recommendation` for rejecting a recommendation without an Action
  mutation target;
* `override_state` for an explicit state correction;
* `override_due_date` for an explicit deadline correction.

Each override has a timezone-aware timestamp and may carry structured reason.
The first two operations require the corresponding target state. Policy must
give explicit user intent higher authority than an unreviewed model
interpretation.

This contract does not define override locking or UX. Cancellation is scoped to
the current Action and never suppresses future Action creation in its
Conversation.

## Downstream dependency surface

H4B2 should depend on the domain types without changing them or importing
provider code. Its storage mapping should preserve:

* `Action.action_id`, `conversation_id`, lifecycle state, goal/resolution
  text, due date, and timestamps;
* `ActionEvent.event_id`, Action/Conversation IDs, event type, timestamps,
  previous/resulting states, origin, evidence references, provenance, and due
  date update;
* completeness facts represented by `HydrationCompletenessInput`.

H4B2 owns table names, SQL constraints, serialization, indexes, and migration
versioning. It must retain legacy `action_state` and must not backfill or
dual-write it as part of this contract task.

H4B4 should depend on:

* `Action` and `ActionLifecycleState`;
* `TransitionRecommendation` and its three recommendation kinds;
* `HydrationCompletenessInput`;
* `UserOverride`;
* `is_transition_structurally_allowed`, `is_active_state`, and
  `is_terminal_state`;
* `ActionProvenance`, `EvidenceReference`, and `DueDateUpdate`.

H4B4 returns `PolicyDecision` and does not persist, call providers/models, or
generate Action IDs. H4B5 interprets an allowed `create` operation, generates
the opaque Action ID, and invokes H4B3 to persist the projection and event.

## Repository audit note

The H4A audit describes H3B conversation and hydration modules that are
present as uncommitted files in the source checkout but are absent from the
exact committed base used by this branch. H4B1 therefore avoids importing
those modules and exposes only `ConversationId` and
`HydrationCompletenessInput`. The mismatch must be resolved by the
supervising workflow when H3B changes are accepted; it is not silently
redesigned here.

No schema, legacy `action_state`, classifier, tracking behavior, hydration
fetching, runtime orchestration, provider/model client, or canonical database
was changed by H4B1.
