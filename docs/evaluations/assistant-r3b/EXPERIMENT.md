# Finder / Reporter / Claim Validation: frozen experiment design

Base: accepted R3 `1482910578ac5c8d83caa8852828c8aff55919e9`.
The rejected R3A branch is not an ancestor of this implementation.

Hypothesis: isolating final-answer grounding from retrieval planning can reduce
unsupported additions without the retrieval regression observed in R3A.

## Architecture and experimental controls

One LangGraph workflow contains the unchanged accepted Finder subgraph, a
deterministic evidence-packet adapter, one tool-free structured Reporter call,
and a deterministic claim validator. Finder's original terminal prose is
discarded; preserving the original prompt verbatim takes precedence over
rewriting it to stop producing an internal draft. Reporter never sees that
draft, previous questions, tool-call arguments, or the Finder transcript.

Reporter receives the original question, frozen UTC date, and actual records
returned by successful tools. IDs are namespaced (`action:`, `action_event:`,
`email:`); provenance pointers do not become materialized evidence. Existing
record fields and bounds are reused, and duplicates are merged by typed ID.
The packet flags incomplete histories and tool failures. Loop completion does
not assert exhaustive inbox coverage. A partial packet may still support a
useful answer after a Finder safety stop; the API retains `safety_limit`.

Reporter uses the same model factory/configuration as Finder, with native strict
JSON-schema structured output. It cannot bind retrieval tools. The complete
experiment permits at most six Finder model calls and one Reporter call; the
Finder's four-tools-per-turn bound remains unchanged. No retry, critic, or
feedback edge returns rejected claims to Finder.

The public/API default remains the accepted runtime until this experiment is
reviewed. Explicitly select `--assistant-runtime claim-validation` in the local
API, or `--runtime claim-validation` in evaluation. Slash commands inherit the
existing deterministic implementation and bypass both models.

Frozen: model ID and low reasoning, original Finder system instruction,
retrieval services/tools/descriptions, lexical search, 300-character excerpts,
20-event tool history, timeline bounds, 41-case dataset and gold, UI, Action
semantics, slash commands. No dependencies are added. The API selector and
evaluation observation seam are the only edits to existing modules.

## Validation and limitations

Claims carry text plus supporting packet IDs. The validator checks IDs and
recognized completion, date, outbound-reply, deadline, absolute-negative and
personal-attribute patterns. A completed record's creation/update time is not
completion timing; an actual dated completion transition can establish it.
Unknown or generic event timestamps cannot. English relative completion dates
fail closed; explicit ISO or month/day forms are recognized.

This is deliberately **not full semantic entailment**. A real citation does not
prove arbitrary text, actor identity, all temporal paraphrases, or the exact
deadline stated. A relevant outbound message is a necessary but not sufficient
condition for any particular claimed reply. Independent semantic review remains
mandatory. Gendered wording is conservatively rejected because current normalized
records have no authoritative personal-attribute fields. This can over-reject
quoted pronouns. Broad negation qualifiers and sentence-level matching are also
known heuristic limitations, to be measured rather than silently claimed solved.

Invalid claims are removed and the answer is rebuilt in order from surviving
claim texts. Unchecked `answer_text` and `uncertainty` prose never reaches the
user. A fixed uncertainty sentence replaces the latter. If all claims fail,
the response says retrieved evidence cannot establish the facts. No second
model attempt occurs. Responses retain the existing 4,000-character/40-source
caps. Source lists remain retrieved context, not a new claim-specific citation
system; source relevance is still measured independently.

## Reproduction

From repository root in PowerShell (use the project's installed Python):

```powershell
$env:PYTHONPATH='backend/app'
python -m unittest discover -s backend/tests -q
python -m evaluation.assistant_eval.runner --runtime claim-validation --output evaluation_runs/assistant-r3b-offline
# Explicitly authorized synthetic-only live run; output must not exist.
python -m evaluation.assistant_eval.runner --runtime claim-validation --live --output docs/evaluations/assistant-r3b/run
```

All 41 cases, including seven deterministic commands, are selected. One attempt
per natural-language case, provider retries zero, no model sweep. Trace files
contain synthetic records only and capture both model calls, packet, proposal,
validator decisions, final API response and database snapshot equality. No keys,
provider bodies or reasoning blocks are serialized. Review annotations must be
fresh, bound to the immutable run fingerprint, and checked with the unchanged
R3 metric implementation. Baseline and rejected R3A artifacts are not edited.

Guardrails: target roughly R3's 94.12% fact coverage / 96.97% evidence recall,
no loop failures, materially fewer than six unsupported reviewed claim units.
One added model call is expected; report its actual latency/token cost.
Decision must be ACCEPT, REJECT, or NEEDS_FOLLOWUP based on observed tradeoffs.
