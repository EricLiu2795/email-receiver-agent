# Assistant evaluation baseline

The [baseline report](REPORT.md) is the starting point. The authoritative reviewed
scores are [metrics-final.json](baseline/metrics-final.json), not an aggregate
accuracy claim about real mailboxes.

This is a synthetic, read-only evaluation of the existing Assistant. It does not
change the product runtime. All 41 cases ran once: seven deterministic commands
and 34 GPT queries. No case was dropped or retried to improve its answer.

## Artifacts

- [Frozen dataset](baseline/dataset.json): fixtures, semantic facts, forbidden
  claims, acceptable tool plans and source IDs, frozen before model execution.
- [Manifest](baseline/manifest.json): runtime commit/file hashes, configuration,
  selected cases and frozen clock. [Completion](baseline/completion.json) records
  actual coverage.
- `baseline/<case_id>.trace.json`: query, API answer, individual model calls,
  tool arguments/results, provenance, usage, timings and no-mutation check.
- [Catalog](baseline/catalog.json): synthetic source IDs and actual persisted
  Conversation associations. No raw provider payloads or database is committed.
- [Lexical probes](baseline/lexical_probes.json): independent literal/oracle
  comparisons; oracle terms were never supplied to the live model.
- [Review notes](review-notes.json): explicit analyst judgments and rationales.
  [Bound final review](baseline/reviews-final.json) ties every judgment to the
  exact trace hash. This is a Codex analyst review, not independent human grading.
- `mechanical-metrics.json` contains unreviewed measurements. `reviews.json` and
  `metrics.json` preserve the initial review, superseded by the `*-final.json`
  files after a second offline pass caught an unsupported pronoun in
  `why-recruiter`. No trace, fixture or model attempt was replaced.

## Run offline

From the repository root, using the normal backend Python environment:

```powershell
$env:PYTHONPATH='backend/app'
python -m evaluation.assistant_eval.runner --output evaluation_runs/my-offline-run
python -m evaluation.assistant_eval.metrics evaluation_runs/my-offline-run --output evaluation_runs/my-offline-run/metrics.json
python -m unittest discover -s backend/tests -p test_assistant_evaluation.py -v
```

The default runner uses a fake model, never requires an API key, and must not be
interpreted as a GPT quality benchmark. Focused tests use scripted single- and
multi-step tool calls, tool errors and a looping model as well as replaying the
committed synthetic baseline. The runner creates a fresh temporary SQLite
database via the actual storage/repository APIs and refuses an existing output
directory. There is deliberately no private-database input option.

To recompute the final baseline metrics without any provider calls:

```powershell
$env:PYTHONPATH='backend/app'
python -m evaluation.assistant_eval.metrics docs/evaluations/assistant-r3/baseline --reviews docs/evaluations/assistant-r3/baseline/reviews-final.json --output evaluation_runs/r3-recomputed.json
```

The parent output directory must exist. All JSON writers refuse replacement.

## Explicit live run

Only after approving a new experiment and configuring the normal Assistant model:

```powershell
$env:PYTHONPATH='backend/app'
python -m evaluation.assistant_eval.runner --live --output evaluation_runs/my-new-live-run
```

This sends synthetic queries and only runtime-selected bounded tool results to
the configured OpenAI endpoint. It uses the current runtime settings, zero
provider retries and one attempt per case. The baseline guard requires
`gpt-5.6` or `gpt-5.6-sol` with low reasoning. `--case-ids` can select an explicit
subset; omitted IDs and category coverage are recorded. Do not compare a sampled
run with the complete baseline without stating the different coverage.

The runner records only text output, standard tool calls, usage and safe error
type/status. It does not record keys, headers, clients, raw provider responses or
reasoning content. The API answer is the scored output, including its existing
no-source uncertainty fallback. `model_calls` still permits inspection of the
pre-fallback model text.

## Semantic review protocol

Read each answer alongside its gold and actual tool results. Accept equivalent
facts and valid alternative plans, not exact wording or a single tool sequence.
An ID mentioned in an Action's supporting-evidence pointers is not proof that
the referenced email entered the model context.

Record covered fact IDs, supported/unsupported/contradicted claim units, evidence
IDs, dimension judgments, unnecessary calls and one primary failure cause.
`null` means a dimension was not rated, not that it passed. Missing required facts
fail answer quality even when a safe abstention is the right response to limited
context. Conversely, full required-fact coverage does not excuse extra invented
facts. Dates and personal attributes count, including inferred completion dates
and unsupported gendered pronouns.

Use `python -m evaluation.assistant_eval.review <run-directory>` to obtain the
run fingerprint, then author notes matching the shape of `review-notes.json`.
Bind and score them offline:

```powershell
python -m evaluation.assistant_eval.review <run-directory> --notes <notes.json> --output <new-reviews.json>
python -m evaluation.assistant_eval.metrics <run-directory> --reviews <new-reviews.json> --output <new-metrics.json>
```

The validator rejects stale trace hashes, unknown fact IDs and supported claims
citing entities never retrieved. It does not automate semantic judgment or prove
that a review is correct. Unreviewed answers receive no semantic score. Every
failed reviewed case needs a primary cause. A second independent review is useful
before treating these small-sample results as a release gate.
