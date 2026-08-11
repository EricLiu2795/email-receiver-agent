# Conversation tracking and selective hydration (H3B)

H3B adds selective conversation evidence enrichment without changing the Inbox
query or synchronizing the Sent mailbox globally.

## Three independent decisions

The single structured classifier inference returns three separate concepts:

* **Priority** - how important the current message is now.
* **Action required** - whether the user has an unresolved responsibility now.
* **Conversation tracking** - whether future messages are likely to affect a
  decision, obligation, schedule, pending outcome, or ongoing process enough to
  justify selective provider refresh.

`should_track_conversation` is intentionally not derived from
`requires_action`. A no-action project update can be trackable, while a
one-shot form can be actionable without being worth ongoing hydration.

`tracking_reason` briefly explains why future updates matter. `tracking_goal`
describes the outcome worth monitoring. Both are concise advisory text, not
action-lifecycle state.

## Application-owned state

The classifier is an advisor. `storage.tracking_policy.apply_tracking_recommendation`
owns the boundary that writes `tracked_conversations`. A positive
recommendation creates one row per internal conversation and can fill missing
reason/goal text. Tracking is monotonic in H3B:

```text
untracked + true  -> tracked
untracked + false -> untracked
tracked + true    -> tracked
tracked + false   -> still tracked
```

A later "Thanks!" message cannot close an interview conversation. Completion,
manual dismissal, and untracking belong to a future Action/Tracking Lifecycle.

## Hybrid flow

```text
new Inbox message
    -> persist and resolve internal conversation
    -> one classifier inference
       -> priority / action / tracking recommendation
    -> apply application tracking policy
    -> if newly trackable, hydrate once when a provider capability exists

each later normal Email Agent run
    -> refresh every tracked conversation once
    -> persist returned messages as evidence only
```

The orchestration lives in
`backend/app/services/conversation_hydration.py`. It calls the H3A
provider-neutral capability and contains no Gmail API calls. Missing provider
conversation hints and unsupported providers leave tracking intact and skip
hydration. Provider failures are isolated: the trigger email, classification,
and tracking row remain committed so a later run can retry.

Hydrated sibling messages are not passed through the legacy operational
classifier and do not create `action_state` rows. Outbound messages are
retained as conversation evidence only. The normal Gmail query remains
`in:inbox`; selective hydration is the only H3B path that can discover a
tracked conversation's user reply.

Hydration results remain list-compatible while exposing `complete` and
`skipped_message_count` when a provider had to skip malformed siblings.
