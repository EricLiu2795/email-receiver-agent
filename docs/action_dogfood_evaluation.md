# H4 Action dogfood evaluation

The H4-D2 evaluator is a read-only projection over the current H4 interpretation
and pure policy stack. It never constructs an `ActionRepository`, writes an
Action or ActionEvent, calls Gmail, or embeds a second prompt. Real datasets and
all derived outputs must remain in ignored/private locations outside tracked
source.

Run a zero-provider validation first from `backend/app`:

```powershell
python -m evaluation.run_action_dogfood `
  --dataset-dir "<private-round1-directory>" `
  --output-dir "<private-output-directory>" `
  --modes no_classifier_context production_context full_persisted_context
```

The dry-run strict-loads labeled gold, snapshots hashes, constructs the exact
body-bounded production requests, fingerprints them, identifies within-case
deduplication, validates scorer execution, and makes zero provider calls. Add
`--live` only after reviewing its manifest. An existing live `predictions.jsonl`
is never overwritten, which prevents accidental stochastic reruns.

## Context semantics

- `no_classifier_context` supplies an empty `requires_action_by_message` map.
- `production_context` is a reproducible fresh-run replay. It supplies exported
  message-level `requires_action` values only for messages eligible for the
  current non-outbound classification path, as the production run service does
  for newly classified messages.
  Historical current-run membership is not present in the fixture, so
  `historical_production_context_reconstructible` is always reported as false.
- `full_persisted_context` supplies every exported/persisted message-level
  `requires_action` value. It never supplies priority, rules, suggested actions,
  tracking goals, or tracking recommendations.

Request fingerprints cover the current H4 instructions plus the exact bounded
provider contents, while excluding timing, usage, and run metadata. Identical
requests for modes of the same case reuse one raw interpretation and policy
projection.

## Scoring boundary

Structural scoring evaluates the model recommendation separately from policy
safety. A bad recommendation remains a model error even when policy rejects or
defers it. An unsafe mutation is counted only when current pure policy returns
an authorized allow and the projected mutation conflicts with frozen gold.

Multi-Action alignment maximizes supporting-evidence Jaccard overlap (weighted
twice) plus normalized goal-token Jaccard overlap. Lifecycle and deadlines are
never matching features. Equal optimal assignments are marked for human review.
Goal token similarity is reported only as a non-primary lexical diagnostic; it
is not semantic correctness.

Provider failures are explicit and excluded from scored prediction
denominators. There is no fallback classifier or synthetic substitute.
