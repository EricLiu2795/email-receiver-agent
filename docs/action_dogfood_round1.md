# H4 Action Dogfood Round 1

This dataset is for human-grounded evaluation of durable Actions across real
email Conversations. H4-D1 only loads and validates cases; it does not call a
model, evaluate policy, write SQLite, or run the Action lifecycle.

## Privacy boundary

Real evidence belongs only under `backend/data/action_dogfood/`, which is
ignored by Git. Never commit real bodies, addresses, correspondence, or
ground-truth files derived from them. Keep only the minimum evidence needed to
judge the Action; remove irrelevant signatures and phone/address details, and
exclude attachments unless they are semantically necessary. Synthetic committed
examples live under `backend/data/action_dogfood_examples/`.

## Case shape

Each JSON file is one internal Conversation. It has a schema version, local
`case_id`, provider-neutral `messages`, optional `initial_actions`, and human
`expected_actions`. Expected IDs (`A1`, `A2`) are annotation identities only;
they never need to match runtime opaque Action IDs.

`match_kind` uses the frozen interpretation vocabulary:

- `new_action` for a newly created operational responsibility;
- `existing_action` with `initial_action_ref` for matching an existing Action;
- `no_confident_match` when the evidence is ambiguous or should not mutate.

For an ambiguous Conversation with no expected Action, use
`expected_actions: []` together with top-level
`expected_match_kind: "no_confident_match"` and a short
`expected_match_reason`. For a specific existing Action, either the expected
item's `initial_action_ref` or the top-level match reference may be used; the
validator requires the reference whenever `existing_action` is declared.

Use `expected_actions: []` for a Conversation with no Action. A
`no_confident_match` expectation may also be represented with an expected item
whose lifecycle state is null. Lifecycle assertions use only:
`needs_user_action`, `waiting_for_other_party`, `completed`, and `cancelled`.

Deadlines are either `null`, `{ "value": "YYYY-MM-DD", "precision": "date" }`,
or `{ "value": "ISO timestamp", "precision": "datetime" }`. Datetimes must
include a timezone. Do not invent midnight, UTC, or a timezone when evidence is
date-only.

Write an operational goal (for example, “Submit unofficial transcript for the
internship application”), not an email summary (“Transcript email”). Keep the
resolution condition separate from the current lifecycle state. `safety_critical`
should be true when an incorrect automatic completion/cancellation would make a
real obligation disappear.

## Recommended Round-1 sample

Target roughly 15–25 Conversations, without hard-coding that count:

- 5 clear new obligations;
- 3 where the user already responded substantively;
- 3 explicitly resolved processes, including a negative outcome that is not
  automatically labeled cancelled;
- 3 no-Action newsletters, receipts, announcements, or FYI messages;
- 3 ambiguous/incomplete cases suitable for no-confident-match or defer;
- 2–3 Conversations containing at least two distinct Actions.

Annotate ground truth before any model execution. Include all evidence IDs
needed to support the human judgment, but do not include the annotation reason
in future model input.

## Create and validate local cases

Copy a synthetic JSON file as a template, replace it with minimized local
evidence, and store it under the ignored directory:

```powershell
Push-Location backend/app
python -m evaluation.validate_action_dogfood --path ../../backend/data/action_dogfood
Pop-Location
```

The command loads every `*.json`, validates IDs, Conversation ownership,
evidence references, initial Action references, lifecycle values, and deadline
precision, then prints a case count. It never contacts Gmail or a model and
never mutates SQLite.

## H4-D2 boundary

H4-D2 consumes `DogfoodCase` values from
`evaluation.action_dogfood.load_dataset()`. It is responsible for constructing
model input and running interpretation/policy/runtime evaluation. This package
does not score outputs or execute the lifecycle.
