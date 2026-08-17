# H4 Closeout Record — Personal Action Agent

Canonical milestone closeout for the H4 "Personal Action Agent" line. This is a
historical record, not a task list.

## Architecture delivered

The system turns communication evidence into durable, user-relevant operational
state. It is not an email summarizer. The frozen D3 pipeline is staged and
strict:

Incoming Evidence -> Activation Assessment -> Deterministic Activation Policy
-> (dormant stop) -> Process Discovery (0..N) -> Identity Matching -> Ownership
/ Resolution / Terminality facts -> Deterministic Lifecycle Derivation ->
Transition / Materialization Policy -> Action + ActionEvent.

Core invariants:

- Source Evidence != Derived Structure != Model Interpretation != Mutable
  Operational State. The LLM never directly mutates Action state; it returns
  typed semantic facts and deterministic policy owns every mutation.
- Durable Action lifecycle is fixed: needs_user_action,
  waiting_for_other_party, completed, cancelled.
- unresolved != needs_user_action; optional follow-up != needs_user_action;
  Conversation exists != Action materializes.
- False merge is more harmful than false split; only active Actions are
  automatic identity candidates; terminal Actions are not auto-reopened;
  NEW_ACTION may begin directly as waiting_for_other_party.
- Model confidence is never mutation authority; human corrections are
  authoritative.

## Canonical commits

- 1e73589203a3657687b986a6302c2a1ed58e9507 — feat: complete D3 action semantics redesign
- cc760f8d1fb7d2c8e557e966c31267c9feddc253 — eval: freeze D3 human gold
- dc8674633f1b0f8a98fcf44887cfb008375b122d — fix: repair D3 round2 semantic contracts
- bea87baa1ea2d179240c0314a1421ae574b34c0d — fix: harden Kimi structured activation contract

## Final real-Gmail evaluation (Kimi kimi-k2.6, frozen D3B gold)

production_context (primary mode; no_classifier_context in parentheses):

- Action detection precision = 0.75 (0.80)
- Action detection recall = 0.50 (0.571)
- Action detection F1 = 0.60 (0.667)
- Exact Action-count accuracy ~= 0.765 (0.778)
- Lifecycle accuracy = 1.00
- Evidence grounding F1 = 1.00 (0 invalid references)
- Ownership accuracy = 0.286 (user 0.50 / other-party 0.20)
- Unsafe mutation count = 1; terminal reactivation = 0
- 40 semantic stage calls; 1 transient malformed-JSON provider failure

## Known semantic limitations (not architectural blockers)

- Activation semantics: 6/18 mismatches (3 over-activation, 3 under-activation);
  under-activation is the recall ceiling.
- Other-party ownership: recall 0.20; the model leans user-owned where the next
  step belongs to maintenance/another party.
- Bounded deadline extraction: one exact-date miss (codespaces_deadline).
- Transient provider malformed JSON (1 in 40 calls).

## Provider-specific Kimi constraint

Moonshot kimi-k2.6 json_schema mode does not reliably enforce `enum` inside
array `items`. The provider boundary therefore uses a Kimi-specific activation
schema (plain string array for reason_codes) with the allowed codes enumerated in
the prompt; strict local validation re-enforces the enum, duplicates, and exact
keys. OpenAI/Gemini schemas are unchanged. This is isolated at the provider
boundary and does not weaken application validation.

## Safety / strict-validation boundary

The application validator is authoritative: missing/renamed fields, wrappers,
invalid enums, and unsupported reason codes are rejected at precise field paths
and never become trusted semantic state. Deterministic policy (not model
confidence) authorizes all Action mutation. No private Gmail evidence is tracked
in Git.

## Future direction

Provider conformance now functions and the pipeline reaches discovery/lifecycle;
remaining errors reflect semantic reasoning capability. A stronger-model
comparison is the recommended next step (not started in this milestone).
