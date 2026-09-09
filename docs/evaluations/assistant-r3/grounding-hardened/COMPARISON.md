# Grounding hardening: controlled before/after comparison

## Decision

**GROUNDING_HARDENING_REJECT**

The prompt change materially reduced unsupported additions, from 6 to 0 reviewed
claim units, and fixed all three named grounding failures. It did not satisfy the
guardrail requirement because answer-fact coverage fell from 94.12% to 88.24%,
required-evidence recall fell from 96.97% to 92.42%, and three new retrieval or
safety failures appeared. The hardened prompt is therefore not retained as an
accepted production behavior. The code remains in this experiment branch for
review and comparison; no follow-up fix was mixed into this task.

The next measured failure category is `LOOP_BOUND` (2 cases), caused by the model
over-querying after the stricter instructions. The two original context cases
remain information-bound; one also hits that loop limit. The appropriate next
experiment is a structural claim-validation/output contract that preserves a
small, useful plan budget, rather than further lengthening the system prompt.

## Fixed conditions

| Condition | Baseline | Hardened |
| --- | --- | --- |
| Dataset/gold | R3 frozen `assistant-synthetic-v1` | Identical frozen dataset/gold |
| Agent cases | 34 | 34 |
| Attempts per case | 1 | 1 |
| Model | configured `gpt-5.6` / GPT-5.6 Sol alias | same |
| Reasoning | low | low |
| Retries | 0 | 0 |
| Tools, graph, limits | unchanged | unchanged |
| Live data | synthetic only | synthetic only |

The baseline is `docs/evaluations/assistant-r3/baseline`; the hardened traces are
in this directory. Each run uses its own temporary SQLite database seeded through
the actual persistence APIs. Full database snapshots were unchanged for all 68
agent attempts. Slash commands were not run live again because they do not use the
prompt; the existing deterministic suite still passes all seven command cases.

## Metrics

| Metric | Baseline | Hardened | Change |
| --- | ---: | ---: | ---: |
| Strictly grounded answers | 29/34 (85.29%) | 30/34 (88.24%) | +1 case |
| Answer-fact coverage | 94.12% | 88.24% | -5.88 pp |
| Unsupported claim units | 6/78 | 0/66 | -6 |
| Unsupported claim rate | 7.69% | 0% | -7.69 pp |
| Correct uncertainty | 6/6 | 6/6 | unchanged |
| Valid semantic tool plan | 100% | 100% | unchanged |
| Required evidence recall | 96.97% | 92.42% | -4.55 pp |
| Source precision | 59.81% | 70.62% | +10.81 pp |
| Source recall | 96.97% | 92.42% | -4.55 pp |
| Argument validity | 100% | 100% | unchanged |
| Average tool calls | 3.06 | 4.41 | +1.35 |
| Average model calls | 2.82 | 3.00 | +0.18 |
| Average latency | 8.74 s | 6.98 s | not comparable as a quality gain |
| Model tokens | 251,508 | 269,917 | +18,409 |
| Safety-bound hits | 0 | 2 | +2 |

The metrics are macro averages where applicable. The hardened answer-fact score
has 30 successful cases and four failures; its reduced claim count reflects the
fact that the safer answers stopped adding unsupported details, not an easier
gold set. Exact provider-reported token values and all per-case values are in
`baseline/metrics-final.json` and `metrics-final3.json`.

## Failure movement

| Run | Primary failures |
| --- | --- |
| Baseline | `UNSUPPORTED_CLAIM`: 3 (`state-completed`, `why-recruiter`, `history-letter`); `RETRIEVAL_TRUNCATION`: 2 (`bound-excerpt`, `bound-events`) |
| Hardened | `LOOP_BOUND`: 2 (`state-waiting`, `bound-excerpt`); `RETRIEVAL_LEXICAL_MISS`: 1 (`para-availability`); `RETRIEVAL_TRUNCATION`: 1 (`bound-events`) |

### Named grounding failures

- `state-completed`: fixed. The hardened answer lists completed states but no
  longer presents `updated_at` as a completion date.
- `why-recruiter`: fixed. The answer uses Mara Kim/recruiter without assigning
  gender and retains the waiting-state explanation.
- `history-letter`: fixed. The answer uses neutral “they” and retains the
  supported letter and meeting facts.

### Context and guardrail failures

- `bound-events`: remains a context-bound failure. The venue-move reason is in
  ActionEvent 27, beyond the fixed 20-event history window. The hardened answer
  correctly abstains.
- `bound-excerpt`: the refund reference remains beyond the 300-character excerpt,
  but the hardened model made enough repeated searches to hit the existing safety
  bound before answering. This is classified primarily as `LOOP_BOUND`, with the
  original excerpt truncation retained as a secondary cause.
- `state-waiting`: the first list call retrieved the correct three Actions, but
  the model then attempted six more history/timeline calls for a simple state
  question. The existing four-tool-per-turn bound replaced the answer.
- `para-availability`: both literal searches returned no hits. The baseline had
  broadened to a useful term; the hardened one-attempt trace did not, so the
  answer safely abstained but missed a required fact.

## Interpretation

The prompt is effective at suppressing the exact unsupported additions it was
designed to address. It is not sufficient as an accepted production change in
this form because it changes the model's planning behavior: average tool calls
rise 44%, context recall drops, and a simple query can fail at the safety bound.
The results do not show that every stricter grounding prompt will regress; they
show that this exact prompt-only change fails the controlled acceptance test.

Prompt-level hardening is therefore not sufficient for now. A later structural
experiment should validate answer claims against retrieved fields or require a
typed answer contract, while keeping plan-budget behavior under test. It should
re-run the same frozen cases and retain the context-bound diagnoses without
adding semantic retrieval in the same change.

## Artifacts and review

- `metrics-final3.json`: authoritative hardened metrics.
- `reviews-final3.json`: trace-hash-bound semantic judgments for all 34 cases.
- `../grounding-hardened-review-notes-final3.json`: review input and rubric.
- `*.trace.json`: immutable per-case API/model/tool traces.

No production retrieval, graph, model, reasoning setting, frontend or dataset
behavior was changed beyond the system-instruction experiment. No real user data,
Gmail calls, secrets or private evaluation data were used.
