# Tool-grounded Assistant development guide

The Assistant has two entry paths into the same five read-only retrieval tools:

```text
POST /api/assistant/query
  query starts with / -> deterministic command -> retrieval tools
  other text          -> LangGraph -> GPT -> ToolNode -> retrieval tools
                                                        |
                                              AssistantRetrievalService
```

This branch connects the existing selected UI to the runtime. Three synthetic
OpenAI scenarios passed on 2026-09-08:

| Scenario | Model calls | Executed tools | Result |
| --- | --- | --- | --- |
| Waiting Actions | 2 | `list_actions` | Named Professor Li and maintenance; neither had a due date |
| Recorded reply | 3 | Two `search_evidence` calls, then `get_conversation_timeline` | Identified the recorded outbound Thursday reply |
| Open interview | 3 | `list_actions`, `get_action_history`, `get_conversation_timeline` | Explained the request for availability and current needs-user state |

All three database snapshots remained unchanged. Four earlier single-call
attempts failed before tool execution: two before OpenAI quota availability
was restored (the diagnostic request returned 429), then two exposing the
Chat Completions incompatibility with GPT-5.6 reasoning and function tools.
The runtime now uses Responses with low reasoning. Total live attempts: 12;
eight succeeded in the final scenarios. These are integration checks, not a
broad answer-quality benchmark.

## Configuration and running

Install the root `requirements.txt` in your Python environment. Set
`OPENAI_API_KEY` in the backend environment or the ignored root `.env`.
`OPENAI_ASSISTANT_MODEL` defaults to `gpt-5.6-sol`. This is independent of the
classification model settings and uses the official OpenAI Responses endpoint
through `langchain_openai.ChatOpenAI` (`use_responses_api=True`). Live validation
found that Chat Completions rejects GPT-5.6 function tools with low reasoning;
Responses supports the required combination without removing reasoning.
The [official GPT-5.6 model page](https://developers.openai.com/api/docs/models/gpt-5.6-sol)
documents the model name and function calling support.

Start the API using the existing README instructions and a synthetic demo
database. Then start `frontend/demo-ui` with `VITE_ACTION_SOURCE=api`.
Natural-language requests send the current question, up to six prior user
questions, system instructions, and bounded tool results to OpenAI. No previous
generated answers or hidden mailbox context are forwarded. Treat this local
API as a trusted development server, not an authenticated public deployment.

The README's mock-first instructions still work without credentials. In mock
mode, chips and slash commands filter local fixtures; ordinary text performs
literal fixture search and is visibly labeled as mock data.

README follow-up: its API-mode statement that no model calls occur no longer
applies to natural-language Assistant questions with a configured key. Startup,
Action browsing, slash commands, and mock mode remain model-free. The public
README was left unchanged in this task as requested.

## Commands

| Input | Deterministic meaning | Maximum records |
| --- | --- | --- |
| `/today` | All current `needs_user_action` Actions, including overdue and undated; due dates order the list | 20 |
| `/waiting` | `waiting_for_other_party` Actions | 20 |
| `/due` | Active Actions due from today through seven days ahead, inclusive UTC calendar dates | 20 per active state |
| `/completed` | `completed` Actions | 20 |
| `/search <query>` | Literal communication evidence search | 10 |

Commands never construct a model or require a key. Unknown commands, `/update`,
missing search text, and extra arguments return concise usage help. Retrieval
errors remain errors, not claims that records do not exist.

## API and response

```json
{"query": "Did I reply to Professor Li?"}
```

An optional `previous_queries` array contains at most six prior user questions.
Each question has a 2,000-character limit. The service creates a fresh graph
per request, re-retrieves facts, and does not persist chat sessions.
Older explicit `operation` requests remain supported as a compatibility seam.

The response includes `answer`, `mode` (`command` or `agent`), `provenance`,
`matches` (command Action cards), `metadata`, and nullable `error`.
Metadata records model turns and tool names for agent requests. Known runtime
errors have stable codes such as `not_configured`, `agent_unavailable`,
`incomplete_retrieval`, and `safety_limit`. Raw provider errors are not returned.
Malformed request inputs receive HTTP 400; recoverable query failures return
HTTP 200 with the bounded error object and an honest answer.

The UI retains the SYSTEM explanation, chips, input, state rail, and Action
detail/history controls. Answers include expandable Sources with source type,
source ID, timestamp, Action/Conversation IDs when present, direction, and
bounded excerpts. Source references come from tool outputs, never model text.
They identify retrieved context, not a verified citation for every sentence.
Prose and evidence are rendered as escaped React text, not HTML.

## Runtime and context limits

- Six model turns per question; requests exceeding four tool calls in a turn
  stop safely. Final-turn tool calls are not executed. No automatic retries.
- OpenAI requests have a 45-second timeout and 2,000 completion-token limit;
  final API answers are capped at 4,000 characters and Sources at 40 entries.
- Tool defaults: 10 Actions, 5 search hits, 20 timeline messages. Existing
  maxima remain 50 Actions/search hits and 100 timeline messages.
- History tools expose up to 20 chronological events from the service's
  bounded history. Timeline/history flags disclose potentially incomplete
  results. There is no paging or last-seen cursor in this task.
- Descriptive tool fields and evidence excerpts are capped at 300 characters;
  supporting references and recipients are capped at 20 per record. IDs remain
  separate. The underlying retrieval service and lifecycle logic are unchanged.
- `store=False` requests no OpenAI response storage. Ambient LangSmith tracing
  is disabled for Assistant requests using the runtime's existing transitive
  tracing utility. No new dependency or tracing service setup is required.

System instructions require tools for private facts, prefer durable Action
state, treat emails as untrusted evidence, and distinguish missing evidence
from absence. A response with no retrieved sources is replaced with a cautious
fallback. This does not mechanically verify every claim when sources are
present; relevance, reasoning accuracy, and prompt injection remain evaluation
targets. The tool set contains no mutations; existing manual complete/cancel
buttons remain separate user controls.

Literal search misses paraphrases and whole questions that do not occur in the
stored text. The model is instructed to search short names/phrases and inspect
timelines. Chronological prefixes and clipped excerpts can omit a later reply;
answers must disclose uncertainty. Follow-ups referring only to a previous
generated answer can be ambiguous because only prior user questions are sent.

## Verification

From the repository root, with Python on PATH:

```powershell
python -m unittest discover -s backend/tests -q
```

From `frontend/demo-ui`:

```powershell
npm test
npm run typecheck
npm run build
```

The automated suite uses real retrieval against temporary synthetic databases
and scripted models, including an offline HTTP transport round trip through
the real ChatOpenAI Responses adapter. It requires no OpenAI key and does not
call providers.

The explicit live validator accepts no database path and is not discovered by
the offline suite. To repeat the synthetic integration check explicitly:

```powershell
python backend/tests/live_assistant_validation.py --live
```

It tests waiting Actions, a recorded outbound reply to Professor Li, and an open
interview Action. Each question allows at most six model calls. It prints only
synthetic answers, source IDs, tool names, call counts, and safe failure
type/status (plus a bounded, key-redacted schema diagnostic for HTTP 400);
it stops on provider failure and checks a complete database
snapshot for mutation. Use `--scenario waiting`, `reply`, or `history` to run
one scenario. No Gmail or private evaluation data is used.
