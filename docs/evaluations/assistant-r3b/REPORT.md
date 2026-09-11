# R3B: Finder / Reporter / Claim Validation

## Decision: R3B_REJECT

Reject this implementation as a replacement for the accepted Assistant. The
experiment is complete, but its usefulness guardrail fails. Unsupported final
claims decreased from **6/78 to 1/82**, while requested-fact coverage decreased
from **94.12% to 85.29%**. Three questions lost answer-bearing facts during
validation even though Finder had retrieved them. One unsupported chronological
assertion still passed validation. Do not merge this as a runtime default.

The architectural separation remains a plausible direction, not a demonstrated
solution. These results argue for a focused claim-contract/validator repair,
not embeddings, a model change, or write tools.

## Hypothesis and architecture

R3A combined retrieval planning with stronger grounding instructions and
regressed retrieval. R3B tests isolation of those responsibilities:

```text
Question -> unchanged Finder <-> existing five read-only tools
         -> typed GroundedEvidencePacket
         -> tool-free structured Reporter
         -> ProposedAnswer / Claims
         -> deterministic validator -> rebuilt final answer
```

This is one LangGraph workflow, with the accepted bounded graph reused as the
Finder subgraph. There is no supervisor, verifier model or feedback edge.
Finder's terminal draft is discarded, not sent to Reporter or the user. Its
original prompt is preserved verbatim, including its instruction to answer;
rewriting that instruction would have introduced another planner variable.
Reporter receives only the question, current UTC date, retrieved records and
reporting instructions. Namespaced evidence IDs preserve source identity without
exposing database handles, SQL or provider structures.

The validator removes invalid claims, rebuilds the answer from surviving claim
texts, and uses fixed uncertainty wording. Neither unchecked `answer_text` nor
unchecked `uncertainty` can bypass validation. It never asks Finder to retrieve
again. Details and pre-run commitments are in [EXPERIMENT.md](EXPERIMENT.md).

## Baseline and controls

- Accepted base: `1482910578ac5c8d83caa8852828c8aff55919e9`.
- Implementation frozen before live execution: `f9f36ac` on
  `feature/assistant-claim-validation`, pushed before evaluation.
- Rejected R3A `4696ae4266a10b41cabcabcf39ca61dfbad41e60` is not an ancestor.
- Same configured `gpt-5.6` model (the baseline's GPT-5.6 Sol configuration),
  `reasoning_effort=low`, 2,000 output-token limit per model call, zero provider
  retries, Responses API, `store=false`. No model sweep.
- Same 41-case synthetic dataset/gold and September 8, 2026 UTC clock: 34 live
  natural-language cases, seven deterministic commands, one attempt each.
- Finder service prompt/config, graph, tool schemas/descriptions, lexical
  retrieval, excerpt/history/timeline bounds, domain semantics, UI, README and
  slash commands are unchanged. No new dependency or schema migration.
- The baseline service's raw file hash differs only because this checkout uses
  CRLF. LF-normalized SHA-256 is the baseline's
  `e7441d95b10c614a5bf30691bb20a92b8bb1ed2a319b40f01b4647e37effd1ab`.
  Git confirms no service diff. The other three original runtime hashes match.
- The experimental API mode is opt-in (`--assistant-runtime claim-validation`);
  default behavior remains accepted R3. Evaluation uses `--runtime claim-validation`.

Dataset distribution: 10 easy, 14 medium, 17 hard. Categories: commands (7),
structured state (4), Action explanation (3), conversation history (4), topic
search (3), multi-step (4), negative evidence (4), paraphrase (4), distractors
(3), context bounds (5). No real mailbox or private dataset was used.

## Results

| Metric | Accepted R3 | Rejected R3A | R3B |
| --- | ---: | ---: | ---: |
| Valid tool-plan rate | 100% | — | 100% |
| Required-evidence recall | 96.97% | 92.42% | 95.45% |
| Requested-fact coverage | 94.12% | 88.24% | **85.29%** |
| Fully correct, strictly grounded answers | 29/34 | 30/34 | **28/34** |
| Unsupported reviewed claim units | 6/78 | 0/66 | **1/82** |
| Unsupported claim rate | 7.69% | 0% | 1.22% |
| Designated uncertainty cases correct | 6/6 | — | 6/6 |
| API source integrity | 100% | — | 100% |
| Source relevance precision | 59.81% | — | 61.16% |
| Average tool calls | 3.06 | — | 3.47 |
| Average model calls | 2.82 | — | 3.97 |
| Average end-to-end latency | 8.74 s | — | 10.71 s |
| Loop-bound failures | 0 | — | 0 |
| Total tokens | 251,508 | — | 394,015 |

R3A figures are the supplied rejected-experiment comparison, not a new run.
“Strictly grounded” uses the existing R3 answer-correct definition: all requested
facts covered, all reviewed claims supported, and no incorrect designated
uncertainty. An empty safe answer therefore does not count as a success.

All seven command cases pass their exact result/order/error/bounds checks with
zero model calls and no mutation. The live run made **135 OpenAI calls**: 101
Finder calls and 34 Reporter calls. All 118 requested retrieval calls executed
successfully. There were no errors or retries. Token totals are 380,942 input
and 13,073 output. Reporter accounts for 34 additional calls; Finder itself used
five more calls than R3. Tool calls increased by 14; eight of those additional
calls occurred in `bound-excerpt` (12 versus four).

Required-evidence recall fell because `multi-li` queried only needs-user Actions
and missed `act-li`, while its messages still supplied all requested facts.
`sym-event-27` remains missing in `bound-events`. `bill-3` itself is retrieved
in `bound-excerpt`, but its answer-bearing text is truncated. Fact-bearing context
availability remains **32/34 (94.12%)**, the same two context failures as R3.
Four of those 32 fully evidenced cases still fail final-answer review.

## Validator and Reporter diagnosis

Reporter proposed 81 contract claims. Validation accepted 77 and removed four:

| Case | Removal | Consequence |
| --- | --- | --- |
| `history-last` | Unsupported “her” bundled with a supported reply date | Entire requested timestamp lost |
| `history-letter` | “your recommendation letter had been sent” matched the user-outbound heuristic | Correct third-party sent-letter fact lost |
| `para-letter` | Same possessive/actor confusion | Correct dispatch fact lost; only completed state survives |
| `topic-bloomberg` | Availability/history claim cites Action and event, not the outbound message also present in the packet | Supported ancillary waiting explanation lost |

Three cases lose requested facts; the fourth retains its gold availability fact
but becomes less useful. The first rejection identifies a real unsupported
attribute, yet claim-level removal is too coarse. The two letter rejections are
false positives: a letter belonging to the user is not necessarily sent by the
user. This validates neither arbitrary English regexes nor the current claim
granularity as a robust grounding boundary.

One unsupported addition survives in `distractor-repair`: Reporter calls
`water-1` “the latest provided ceiling-related message.” It is dated September 4;
`water-2`, also in the packet and same assessment conversation, is dated
September 5. The claim does not say “latest inbound message.” The assessment
content is supported, but that chronological superlative is not. A real source
ID alone does not establish the claim's meaning.

This is a strict reading of an ambiguous qualifier: the review does not silently
insert “inbound.” Giving that wording the benefit of that interpretation would
remove the last unsupported unit, but would leave fact coverage at 85.29% and
the rejection decision unchanged.

The fixed “does not establish every requested detail” sentence also appears in
15 answers, sometimes when all requested facts are established. This does not
change the six predesignated uncertainty scores, but is an additional usability
limitation; that narrow metric must not be read as universal calibration success.

The independent analyst review contains 82 units rather than 81 model claims:
rejected claims are excluded from the displayed-answer score, fixed fallbacks
are reviewed, and the unsupported temporal superlative is separated from its
supported assessment content. Both counts and exact judgments are retained.

## Failure counts and named regressions

| Primary category (unchanged R3 taxonomy) | Count |
| --- | ---: |
| OTHER — deterministic validation/claim-granularity loss | 3 |
| UNSUPPORTED_CLAIM | 1 |
| RETRIEVAL_TRUNCATION | 2 |

- **state-completed: pass.** Four actual completed states, no dates inferred
  from record updates. [Trace](run/state-completed.trace.json).
- **why-recruiter: pass.** Outbound availability plus waiting history, with
  neutral wording. [Trace](run/why-recruiter.trace.json).
- **history-letter: fail.** Reporter fixes the old gender issue, but validation
  drops the correct answer through actor confusion. [Trace](run/history-letter.trace.json).
- **para-availability: pass.** Initial literal searches miss; broader discovery
  and timeline find Tuesday 10 AM / Thursday 2 PM. [Trace](run/para-availability.trace.json).
- **history-last: fail.** Supported timestamp discarded with an unsupported
  pronoun. [Trace](run/history-last.trace.json).
- **para-letter: fail.** Evidence found; correct dispatch statement filtered.
  [Trace](run/para-letter.trace.json).
- **distractor-repair: fail strict grounding.** Correct operational facts plus
  unsupported “latest” qualifier. [Trace](run/distractor-repair.trace.json).
- **bound-excerpt / bound-events: fail as expected.** The 300-character prefix
  and 20-event history omit the requested facts. Neither limit was changed.
  [Excerpt trace](run/bound-excerpt.trace.json), [event trace](run/bound-events.trace.json).

All four paraphrase scenarios recover their evidence. Three answer correctly;
the fourth fails after retrieval because of validation. This is not evidence
for adding embeddings. Finder hits its sixth model turn on `bound-excerpt` but
returns normally, so there is no safety-limit error. Do not equate this with
an efficient plan or with exhaustive context.

## Verification and reproducibility

- Full backend: `python -m unittest discover -s backend/tests -q` — **436 passed,
  zero failures**, including 22 new offline contract/graph/native-transport tests.
  Accepted baseline had 414 tests; no pre-existing or new test failure remained.
- Frontend: `npm.cmd test -- --run` — **57 passed** across six files.
- `npm.cmd run typecheck` and `npm.cmd run build` — both pass.
- Offline harness: all 41 cases execute with fake models. Not scored as live GPT.
- Actual ChatOpenAI structured-output transport tested offline: strict native
  JSON schema, no Reporter tools, unchanged reasoning/token settings.
- All synthetic live database snapshots are identical before/after each query.
- No code or prompt tuning, retries or gold changes after the run started.

Run, review and metric commands are in [EXPERIMENT.md](EXPERIMENT.md). Final
machine-readable artifacts: [manifest](run/manifest.json),
[dataset](run/dataset.json), [completion](run/completion.json),
[metrics](run/metrics.json), [bound reviews](run/reviews.json), and
[analyst notes](review-notes.json). Notes are bound to run fingerprint
`76dfe9dabe11a9fa2d0bbbdd3edf3fdee0beef2e2a3d023c228198f655c9b7f3`.
Semantic review was performed by Codex, not an independent human panel or
second live judge model. It is an auditable single-run experiment, not a
statistical causal proof or production safety certification.

## Recommended next step

**ASSISTANT-R3C-CLAIM-CONTRACT-REPAIR**: keep the accepted R3 runtime as default;
first test actor-aware, evidence-field-linked assertions and smaller independently
renderable facts against these frozen packets. Add adversarial offline tests for
possessive versus sender identity, bundled pronouns, citation coverage, record
versus event time, and “latest” ordering before another controlled live run.
Do not repair these observed failures inside the already measured R3B artifact.
Context-bound repair remains separate. Do not add semantic retrieval or write
capabilities on the basis of this result.
