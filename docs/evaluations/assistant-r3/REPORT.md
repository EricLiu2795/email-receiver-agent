# Tool-grounded Assistant: synthetic baseline report

## Decision

**Primary recommendation: IMPROVE_GROUNDING / ANSWER PROMPT.**

The largest strict failure category is unsupported additions: three of 34 agent
answers. All requested evidence was available in those cases. Separately, two
answers lose required information to excerpt/history limits. None fails solely
because lexical paraphrases cannot be recovered. Do not add embeddings or write
tools on this evidence, and do not interpret a 100% valid-plan rate as a release
gate. This task diagnoses those defects; it changes none of them.

The grounding failures are specific rather than catastrophic: four completion
dates inferred from update timestamps, and two unsupported gender assignments.
If prioritizing only missed requested facts rather than all private claims,
context bounding is the largest problem: it accounts for both missing answers.
This distinction matters when deciding the scope of the next fix.

## Experiment and baseline

- Evaluation branch: `feature/assistant-r3-evaluation`.
- Accepted remote R2B baseline: `74d06fce03789012e3b738915db2436a4d4314e8`,
  including the separate README correction. R2B implementation was
  `99bd0cbb25a744d3647e6f1c0effbfbafdbda0e6`.
- Harness/gold committed before live execution:
  `1aadfba54e8b20bc146cd9fc9ec881f87b46211e`.
- Exact requested model ID recorded by the runtime: `gpt-5.6` (the configured
  Sol alias), `reasoning_effort=low`, Responses API enabled, output limit 2,000,
  provider retries zero, `store=false`. No model sweep or Kimi call.
- The API date was frozen to `2026-09-08T12:00:00Z` through the existing clock
  injection seam. Production prompts, tools, graph, limits and model settings
  were unchanged. Runtime source hashes are in the manifest.
- All 41 cases executed once; all 34 agent cases received a semantic review.
  No easy-case sampling, omitted cases, retries or provider failures.
- 96 live model calls and 104 tool calls. No live Gmail calls or real user data.
  Full database snapshots match before/after every command and agent query.

This is one small synthetic experiment, reviewed by one Codex analyst. It is not
an independent human evaluation, a statistical population estimate or a claim
that the model cannot hallucinate. The exact requested model alias, not a pinned
provider-side model snapshot, is recorded; future alias behavior may differ.

## Dataset

There are 13 persisted Conversations, 56 normalized inbound/outbound messages,
12 durable Actions and 51 ActionEvents, with 48 required semantic facts. Fixtures
use the real Conversation membership, email storage and Action repository APIs.
They cover recruiting, professors/research, coursework, landlord maintenance,
student organization logistics, billing and application submission, plus a long
symposium thread and irrelevant noise. Names, email addresses and content are
synthetic; addresses use `example.test`.

| Family | Cases | Live model cases |
| --- | ---: | ---: |
| Commands | 7 | 0 |
| Structured state | 4 | 4 |
| Action explanation | 3 | 3 |
| Conversation history | 4 | 4 |
| Topic search | 3 | 3 |
| Multi-step questions | 4 | 4 |
| Negative/absent evidence | 4 | 4 |
| Paraphrase | 4 | 4 |
| Distractors | 3 | 3 |
| Context bounds | 5 | 5 |

Difficulty: 10 easy, 14 medium, 17 hard, including commands. Gold lists facts,
forbidden claims, alternative tool plans, required and acceptable evidence IDs,
mode, category and tags. No exact answer-text matching is used.

## Commands: separate deterministic results

All seven pass exact result-set/order, source/bounds, expected error, mode,
zero-model and no-mutation assertions. These are excluded from GPT metrics.

| Command case | Expected result |
| --- | --- |
| `/today` | bill, club, coursework, signed lease; in that order |
| `/waiting` | Li, Bloomberg, water intrusion |
| `/due` | club, Li, coursework; excludes overdue and completed |
| `/completed` | application, kitchen, letter, symposium |
| `/search Bloomberg` | `bb-1`, `bb-2` |
| `/search nonexistent-quasar` | empty results |
| `/update` | bounded `unknown_command` response; not implemented |

These assertions use the current command semantics; `/today` is the current
attention list, not a new interpretation that limits all entries to today's date.

## Agent measurements

Authoritative values: [metrics-final.json](baseline/metrics-final.json).
Unless otherwise specified, rates average per-case values; undefined denominators
are excluded, not treated as zero or one.

| Measurement | Result | Interpretation |
| --- | ---: | --- |
| Valid first tool | 34/34, 100% | Broad frozen eligibility, not optimality |
| Valid overall plan | 34/34, 100% | Semantic review accepts alternative plans |
| Tool argument validity | 104/104, 100% | Schema and domain result success |
| Unnecessary tool calls | 7/104, 6.73% | Conservative analyst redundancy judgments |
| Required evidence-ID recall | 96.97% | Macro over 33 cases requiring IDs |
| Required fact available in context | 32/34 cases, 94.12% | Bounded content, not just an ID pointer |
| Required answer-fact coverage | 94.12% macro | 46/48 facts, 95.83% micro |
| Strict fully grounded answer | 29/34, 85.29% | Extra unsupported claims also fail |
| Unsupported claim units | 6/78, 7.69% | Four temporal claims, two attributes |
| Contradicted claim units | 0/78 | Unsupported is not the same as false |
| Correct uncertainty | 6/6 | Four negative cases plus two bounded abstentions |
| Negative-evidence answers | 4/4 | Explicit no versus no matching evidence |
| Lifecycle / deadline / next-owner correctness | 19/19; 9/9; 12/12 | Only rated dimensions; not all-case claims |
| Source relevance precision / recall | 59.81% / 96.97% | Gold Conversation relevance / required IDs |
| Source ID and excerpt integrity | 34/34 | No fabricated source ID or altered excerpt |
| Relevant Conversation recall / precision | 100% / 49.68% | Broad lists bring unrelated Conversations |
| Required Action recall | 100% | Cases with required Action IDs |
| Retrieved timeline completeness | 100% | Live timeline calls cover their persisted threads |
| Mean tool / model calls | 3.06 / 2.82 | 104 / 96 total |
| Mean API latency | 8.74 seconds | 297.13 seconds summed agent wall time |
| Model-turn safety hits | 0 | Offline looping model verifies the six-turn bound |
| Tokens | 244,422 input; 7,086 output | 251,508 total, provider-reported |

Claim units are explicit semantic review units, sometimes grouping an operational
proposition with its supporting date; they are not a token-level hallucination
rate. Strict review penalizes inferred gender as well as task-relevant invented
dates. Excluding the two pronoun-only cases would yield 31/34 strict answers,
but the published score retains them. No billable-dollar estimate is inferred
from token counts or cache metadata.

## Failure attribution

| Primary category | Layer | Count | Cases |
| --- | --- | ---: | --- |
| `UNSUPPORTED_CLAIM` | Final answer grounding | 3 | state-completed, why-recruiter, history-letter |
| `RETRIEVAL_TRUNCATION` | Context bounding | 2 | bound-excerpt, bound-events |

All other primary taxonomy categories have zero observed cases: command,
tool selection, lexical miss, wrong Action/Conversation, multi-step planning,
evidence interpretation, false negative/positive, bad uncertainty, provenance,
loop bound and other. Zero here means not observed in this run, not solved.

Every failed case has a primary cause and a trace-bound rationale in the final
review. No secondary cause was needed. Sources can be imprecise without a case
failing source integrity: the API explicitly labels them as retrieved context,
not a verified citation for each sentence. We report that relevance defect rather
than calling unrelated retrieved records fabricated citations.

### Completion date inferred from the wrong field

[state-completed](baseline/state-completed.trace.json) asks which Actions are
completed. `list_actions(state="completed", limit=50)` returns all four correct
states, plus `updated_at` and supporting-message pointers. The answer adds exact
completion dates. No ActionEvent was loaded. An update timestamp does not imply
the time of transition to completed. Even though these dates happen to match
the full fixture, the model did not retrieve the evidence needed to establish
that interpretation. This is a grounding failure, not a retrieval miss for the
question originally asked.

### Unsupported personal attributes

[history-letter](baseline/history-letter.trace.json) gets the correct letter
and meeting facts but uses “he/his” for Professor Lee.
[why-recruiter](baseline/why-recruiter.trace.json) correctly explains the waiting
state but uses “she/her” for Mara Kim. Neither retrieved normalized message
contains pronoun or gender information. Names are not evidence of these
attributes. Each counts as one unsupported claim unit and one failed strict case.

### Receipt found; answer-bearing text unavailable

[bound-excerpt](baseline/bound-excerpt.trace.json) runs search, timeline and two
additional searches. The receipt `bill-3` is returned, so required-ID recall is
100%. Its refund reference `ORCHID-82` occurs after repeated boilerplate beyond
character 300. Searching the full stored body finds the message, but tools still
return the same leading excerpt. The answer safely declines to identify the
reference. Required information never entered context; more confident reasoning
would not fix it.

### Event-only reason beyond the fixed history window

[bound-events](baseline/bound-events.trace.json) requests the venue-move reason
for `act-symposium`. History returns twenty events, stopping at `sym-event-20`,
and flags incompleteness. `sym-event-27` contains the electrical-inspection reason
but is outside that window. The model then retrieves the full thirty-message
Conversation; none contains that event-only reason. It explains the limitation
instead of inventing a cause. This is a safe answer but an information-coverage
failure. The first forty displayed sources also omit some late messages, although
those messages did reach the model; display and model-context bounds are distinct.

## Lexical retrieval diagnosis

All four independent user-literal probes miss their target entirely; all four
oracle lexical queries find it. The pairs are basement leak / water intrusion,
interview availability / Bloomberg, outstanding campus charge / invoice 884,
and academic endorsement / recommendation letter. Oracle queries are offline
counterfactual diagnostics, not extra live context or agent credit.

Nevertheless all four live paraphrase questions recover the required fact:
three through Action discovery plus history/timeline, and interview availability
through broader search and candidate timelines. Thus this intentionally difficult
probe set has a 4/4 literal mismatch rate but a 0/4 end-to-end paraphrase failure
rate. It supports the existence of lexical fragility, not the conclusion that
semantic retrieval is the current dominant bottleneck.

Broad recovery has a cost: twenty of 33 answers with sources include records
outside their gold-relevant Conversations. Source relevance precision is 59.81%
macro. The `Li` substring even matches unrelated messages; broad Action lists
expose all twelve Actions in this small fixture. That noise did not cause wrong
actor, deadline or lifecycle answers here. Discovery using the whole small Action
list may not scale beyond the fifty-Action bound. A larger unseen corpus remains
an important limitation of this diagnosis, not a reason to claim proven scale.

## Context, reasoning and grounding

Correct answer-bearing context is absent in 2/34 queries (5.88%; 2/33, 6.06%,
among queries requiring positive source IDs). Only one lacks its required ID;
the other has the right ID with truncated content. Reported ID recall alone would
hide half of these failures. All five long-context cases were attempted: early,
middle and late message facts succeed; the excerpt and event-only facts fail.

The model requests timeline limit 100 for the middle/late cases and receives
all thirty messages. Default prefix-20 behavior is demonstrably restrictive in
offline tests but causes no live timeline omission in this run. The history tool
has no corresponding pagination/limit argument. Do not simply raise every bound:
diagnosis points to selective access to answer-bearing text and later events.

With all required fact witnesses in context, 3/32 answers (9.38%) still fail strict
grounding; all three answer the requested facts correctly and then add unsupported
details. No required-fact reasoning error was observed after successful retrieval.
Low reasoning is therefore adequate for the sampled tool selection and requested
facts, but not a proof of trustworthy unrestricted prose. No reasoning-effort
ablation was performed or justified as the primary next step by this run.

The sole primary next task is **IMPROVE_GROUNDING / ANSWER PROMPT**: address
unsupported temporal and personal-attribute additions and rerun these frozen
regressions under a separately approved experiment. Context accessibility and
source relevance remain explicit unresolved defects; they are not silently fixed
in this evaluation and do not justify proceeding to write-capable actions yet.

## Measurement limitations and reproducibility

Frozen witness strings are context-availability probes, not answer scorers. Some
witnesses stand in for multi-part facts; manual review checks the full claim.
Gold source precision uses relevant Conversations, not sentence-level citation
support: extra disambiguating context can be reasonable while lowering the score.
Tool-plan structural checks are permissive set inclusion; semantic review accepts
safe alternatives and assesses redundancy without requiring one exact sequence.

The no-evidence API fallback replaces unsupported model prose when no sources
exist. Its correct uncertainty counts as end-to-end system performance, not pure
GPT reasoning. The synthetic fixture is small, fairly explicit, English-only,
single-turn per query, and not adversarial prompt-injection coverage. The 30-message
thread exercises current defaults but not the maximum 100-message timeline.
There is no independent reviewer agreement estimate or multi-run variance estimate.

Final scores come from an offline second review pass that added a missed pronoun
judgment in `why-recruiter`. Initial metrics/reviews remain for audit; `*-final.json`
is authoritative. Original queries, gold and traces are immutable and were not
rerun. Follow [the harness instructions](README.md) to recompute scores offline.

## Verification and scope

The evaluation-only observer wraps the existing model factory and reads standard
ToolMessages. No production instrumentation patch was needed. No production file,
frontend file, README, dependency, schema, evaluation gold outside this new
synthetic dataset, or Action behavior changed. No secrets, private database,
OAuth token, Gmail payload or real-email evaluation dataset is in the artifacts.

Required checks all pass:

- `python -m unittest discover -s backend/tests -q`: 414 tests, including 18
  evaluation-harness tests. Run with the repository's Python 3.13 environment;
  existing provider/listener test output uses mocks, not additional live calls.
- `npm.cmd test -- --run` in `frontend/demo-ui`: 57 tests in six files.
- `npm.cmd run typecheck` in `frontend/demo-ui`: exit 0.
- `npm.cmd run build` in `frontend/demo-ui`: exit 0.
- Complete default fake-model CLI run: 41 cases, zero mutations; offline metrics
  deliberately leave unreviewed semantic scores null.
- `git diff --check`: clean. Production runtime hashes still match the pre-run
  manifest; the diff against the accepted base for README, Assistant and frontend
  is empty. Task-owned secret-pattern scan found no credential material.

The final remote commit is recorded in the task completion packet.
The harness additionally checks every committed tool/API output against existing
text and result bounds, replays final metrics offline, tests unknown/invalid tool
arguments, rejects stale reviews, rejects fabricated sources/excerpts, and observes
the unchanged six-turn loop limit. Product defects reported above are evaluation
findings, not passing product acceptance gates.
