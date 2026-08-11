# Email Evidence and History Audit

Status: audit only. No runtime code, schema, migration, prompt, classifier, or
retrieval logic was changed for this document.

The repository currently has two email-processing paths:

1. The SQLite MVP path in `backend/app/run_mvp.py`, used by the canonical local
   database and `EmailAgentService`.
2. The older `backend/app/main.py` path, which uses a JSON seen-ID file and does
   not persist normalized emails, classifications, or digests to SQLite.

The SQLite path is the relevant source for the current `/update` and `/action`
Personal Agent commands, but the second path means “the application” does not
yet have one universal persistence behavior.

## 1. Executive summary

The SQLite MVP retains a useful normalized snapshot of each ingested email:
provider/account/message identity, sender, recipients, subject, one selected
body string, labels, received timestamp, attachment Boolean, and Gmail
`thread_id`. It also retains the latest classification and a current open/closed
action flag. This is enough for basic structured filtering and simple SQL/LIKE
queries over currently persisted messages.

It does not retain the original Gmail API payload, separate plain-text and HTML
bodies, attachment metadata or contents, MIME/header relationships, provider
metadata, classification history, action-transition history, digest membership,
or thread-level state. Classification and action rows are keyed one-to-one by
the email and overwritten on reclassification. The older JSON path retains only
seen identity keys. Consequently, current data is a mutable email snapshot plus
latest interpretation, not an append-only evidence/history system.

The highest-risk gaps before a future History Layer are: the dual SQLite/JSON
source paths; loss of raw/provider and MIME evidence; no classification or
action history; no explicit thread/conversation model; and no schema migration
mechanism beyond `CREATE TABLE IF NOT EXISTS`.

## 2. Complete email lifecycle

### Actual SQLite MVP flow

```text
Gmail API / sample JSON
        │
        ▼
connectors.gmail_connector.load_gmail_emails()
  └─ connectors.gmail_parser.convert_gmail_message_to_email()
     or connectors.sample_connector.load_emails()
        │  list[NormalizedEmail]
        ▼
run_mvp.run_mvp()
  ├─ SQLiteStore.classification_exists()
  ├─ SQLiteStore.upsert_email()
  ├─ StructuredLLMClassifier.classify_email()
  │    or OfflineKimiReplayClient / rule fallback
  ├─ SQLiteStore.upsert_classification()
  │    └─ action_state upsert
  ├─ SQLiteStore.load_classified_buckets()
  ├─ digest.digest_generator.build_digest()
  ├─ render_digest_text()
  ├─ SQLiteStore.record_digest()
  ├─ DeliveryProvider.deliver()
  └─ SQLiteStore.record_delivery()
        │
        ▼
canonical SQLite database: backend/data/inbox_agent.sqlite3
        │
        ▼
personal_agent.service.EmailAgentService
  ├─ get_today_update() -> get_digest()
  └─ get_action_items()
        │
        ▼
MessageRouter -> PersonalAgentRuntime -> personal messaging provider
```

Concrete boundaries:

| Stage | Code and input | Output / transformation | Information loss or caveat |
|---|---|---|---|
| Provider selection | `backend/app/connectors/email_loader.py:get_connector_loader()` and `load_emails()` | Selects `sample`, `gmail`, or explicitly rejects unimplemented `outlook`; aggregates `list[NormalizedEmail]`. | Provider-specific payloads are not exposed beyond the connector. |
| Gmail retrieval | `backend/app/connectors/gmail_connector.py:load_gmail_emails()` | Paginates list references, fetches up to the configured total detail limit, isolates message failures, and calls the converter. | A failed/invalid message is logged and omitted; the original list/detail payload is not persisted. |
| Gmail normalization | `backend/app/connectors/gmail_parser.py:convert_gmail_message_to_email()` | Reads Gmail `id`, `threadId`, headers, `internalDate`/`Date`, labels, selected body, and attachment evidence into `NormalizedEmail`. | Raw payload, all headers, MIME tree, HTML/plain distinction, and attachment metadata are discarded. |
| Sample normalization | `backend/app/connectors/sample_connector.py:load_emails()` | Reads JSON fixture values and parses timestamps through `parse_sample_received_at()` into `NormalizedEmail`. | Only fields represented by the fixture/model exist; no provider payload is retained. |
| Typed contract | `backend/app/models/normalized_email.py:NormalizedEmail` | Validates identity, sender address, recipient list, UTC-aware timestamp, Boolean attachment flag, optional thread ID, and labels. | There is one body field, not separate formats or original source bytes. |
| Duplicate gate | `backend/app/run_mvp.py:run_mvp()` calls `SQLiteStore.classification_exists()`. | If a classification row already exists for the composite email key, the message is skipped entirely. | Existing email evidence is not refreshed on a classified duplicate. |
| Evidence persistence | `backend/app/storage/sqlite_store.py:SQLiteStore.upsert_email()` | Writes/updates the `emails` row and preserves `first_seen_at` on conflict while updating mutable fields and `updated_at`. | It is an upserted snapshot, not immutable ingestion history. |
| Classification | `backend/app/llm/structured_classifier.py:StructuredLLMClassifier.classify_email()` or `backend/app/classifiers/rule_classifier.py:classify_email()` | Produces separate `ClassificationResult` fields: priority, action Boolean, reason, matched rule, suggested action. | No prompt/policy hash, run ID, confidence, latency, token usage, or prior result is attached. |
| Classification persistence | `SQLiteStore.upsert_classification()` | Upserts one row by `email_key`, then writes `action_state` as `open` or `closed`. | A later result replaces the prior result. Fallback is only indirectly visible through the provider string in that row. |
| Bucketing/digest | `SQLiteStore.load_classified_buckets()`, `digest.digest_generator:build_digest()` | Reconstructs `NormalizedEmail` + `ClassificationResult`, buckets by current priority, then creates immutable `Digest`/`DigestItem` values. | Digest items omit body, recipients, labels, and provider/account; digest storage has no item-membership table. |
| Output persistence | `SQLiteStore.record_digest()` and `record_delivery()` | Stores aggregate digest counts/rendered text and delivery attempt metadata. | Rendered text is a snapshot without a structured list of included email keys. |
| Personal Agent read | `backend/app/personal_agent/service.py:EmailAgentService` | Reopens SQLite, loads all current classified rows, renders `/update`/`/today`, or filters current classification action flags for `/action`. | It does not read the legacy JSON state file, classification history, or action transitions. |

### Older JSON path

`backend/app/main.py:main()` loads connectors, converts each typed email through
`storage.state_adapter.to_state_email_dict()`, checks `storage.state_store`,
marks the composite `provider:account:id` as seen, classifies new messages, and
renders a digest. `backend/app/storage/state_store.py` persists only
`seen_email_ids` in `config.STATE_PATH` (`backend/data/state.json`). No email
body, sender, thread, classification, action, or digest is stored there. This
path can therefore report “seen” while retaining no retrievable evidence.

## 3. `NormalizedEmail` audit

The authoritative definition is
`backend/app/models/normalized_email.py:26-75`.

| Field | In-memory semantics | Produced by | Stored in SQLite? | Used downstream | Recoverable later? |
|---|---|---|---|---|---|
| `id` | Provider message ID; required non-empty string. | Gmail `message["id"]`; sample fixture `id`. | `emails.id`; also part of `email_key`. | Deduplication, storage, digest identity. | Yes in SQLite; only composite key in legacy JSON. |
| `account` | Configured/account label; required. | Gmail `GMAIL_ACCOUNT_NAME`; sample fixture. | `emails.account`; composite identity. | Identity/deduplication. | Yes, but it is a configured label rather than a separately validated provider account ID. |
| `provider` | Provider namespace; required. | Connector (`gmail`, fixture value). | `emails.provider`; composite identity. | Identity/deduplication. | Yes. |
| `from_name` | Parsed display name, possibly empty. | Gmail `From`; sample fixture. | `emails.from_name`. | Classifier, digest. | Yes. |
| `from_email` | Parsed sender address; required and must contain `@`. | Gmail `From`; sample fixture. | `emails.from_email`. | Classifier, digest, possible SQL filtering. | Yes. |
| `to` | Normalized `list[str]` recipient addresses. | Gmail `To` through `normalize_recipients`; sample fixture. | `recipients_json`. | Model/pipeline; not shown in digest/service output. | Yes, subject to JSON snapshot. |
| `subject` | Header/fixture subject string. | Gmail `Subject`; sample fixture. | `emails.subject`. | Classifier, digest, action display. | Yes. |
| `received_at` | Timezone-aware UTC `datetime`. | Gmail `internalDate` first, RFC `Date` fallback; sample timestamp parser. | ISO string in `emails.received_at`. | Ordering, digest, date filtering if manually queried. | Yes. |
| `body` | One selected text value. Gmail prefers non-attachment plain text, then HTML, then snippet; sample uses fixture body. | `gmail_parser.extract_preferred_body()` / sample loader. | `emails.body`. | Classifier and reloaded digest source (digest itself omits it). | Partially: selected body only, not original alternatives/markup structure. |
| `has_attachments` | Boolean evidence that a named file or attachment disposition occurs recursively. | Gmail MIME walker; sample fixture. | `emails.has_attachments`. | Digest item and model. | Only Boolean; no attachment identity, filename, MIME type, size, or bytes. |
| `thread_id` | Optional opaque provider thread ID; Gmail `threadId`; sample optional field. | Gmail parser/sample loader. | `emails.thread_id`. | Digest item only; no grouping logic. | Yes as an opaque ID, but not full thread metadata. |
| `labels` | List of provider/fixture labels. | Gmail `labelIds`; sample fixture. | `labels_json`. | Reconstructed model; not used by classifier, digest, or `EmailAgentService`. | Yes as current snapshot, not label history. |

There is no `html_body`, `plain_text_body`, raw MIME, attachment collection,
header map, `snippet`, `in_reply_to`, `references`, `message history`, or generic
provider-metadata field in the model. `NormalizedEmail.to_pipeline_dict()` at
line 67 is only a compatibility adapter and returns a fresh dictionary; it does
not add any missing evidence. The compatibility validator at
`backend/app/models/email_schema.py:validate_email()` reconstructs a
`NormalizedEmail` from a legacy dictionary and returns validation errors; it is
not a persistence layer and retains no additional source fields.

## 4. SQLite schema inventory

The main schema is created dynamically by
`backend/app/storage/sqlite_store.py:SQLiteStore.initialize()` using
`CREATE TABLE IF NOT EXISTS`. The personal chat table is created separately by
`backend/app/personal_agent/storage.py:PersonalChatStore.initialize()` and is
created in the same canonical SQLite file by the runtime bootstrap.

### `schema_meta`

- Purpose: stores the single schema version marker.
- Primary key: `key TEXT PRIMARY KEY`.
- Columns: `key`, `value TEXT NOT NULL`.
- Current behavior: initialization upserts `schema_version = '1'`.
- Foreign keys/indexes: none explicitly declared; the primary key creates the
  SQLite primary-key index.

### `emails`

- Purpose: current normalized email snapshot.
- Primary key: `email_key TEXT PRIMARY KEY`, generated as
  `provider:account:id` by `email_key()`.
- Columns: `email_key`, `id TEXT NOT NULL`, `account TEXT NOT NULL`,
  `provider TEXT NOT NULL`, `from_name TEXT NOT NULL`, `from_email TEXT NOT NULL`,
  `recipients_json TEXT NOT NULL`, `subject TEXT NOT NULL`,
  `received_at TEXT NOT NULL`, `body TEXT NOT NULL`, `labels_json TEXT NOT NULL`,
  `has_attachments INTEGER NOT NULL`, `thread_id TEXT`,
  `first_seen_at TEXT NOT NULL`, `updated_at TEXT NOT NULL`.
- Foreign keys/indexes: no explicit secondary indexes; only the primary key.
- Timestamps: `received_at` is source time; `first_seen_at` and `updated_at`
  are application persistence times.

### `classifications`

- Purpose: latest derived classification for one email.
- Primary key and foreign key: `email_key TEXT PRIMARY KEY REFERENCES emails(email_key) ON DELETE CASCADE`.
- Columns: `email_key`, `priority TEXT NOT NULL`,
  `requires_action INTEGER NOT NULL`, `reason TEXT NOT NULL`,
  `matched_rule TEXT`, `suggested_action TEXT`, `provider TEXT NOT NULL`,
  `model_id TEXT NOT NULL`, `classified_at TEXT NOT NULL`.
- Foreign keys/indexes: one cascading foreign key; no explicit secondary index.
- Timestamps: only latest `classified_at`.

### `action_state`

- Purpose: current action status derived during classification persistence.
- Primary key and foreign key: `email_key TEXT PRIMARY KEY REFERENCES emails(email_key) ON DELETE CASCADE`.
- Columns: `email_key`, `status TEXT NOT NULL`, `updated_at TEXT NOT NULL`.
- Constraints: no SQL enum/check constraint; current code writes only `open`
  or `closed`.
- History: none; there is no created timestamp, transition reason, actor, or
  transition table.

### `digest_runs`

- Purpose: aggregate digest/rendering snapshot.
- Primary key: `run_id TEXT PRIMARY KEY`.
- Columns: `run_id`, `generated_at TEXT NOT NULL`, `total_count INTEGER NOT NULL`,
  `action_required_count INTEGER NOT NULL`, `rendered_text TEXT NOT NULL`,
  `created_at TEXT NOT NULL`.
- Foreign keys/indexes: none; no digest-to-email membership relation.

### `delivery_attempts`

- Purpose: delivery outcome for a digest run.
- Primary key: `delivery_id INTEGER PRIMARY KEY AUTOINCREMENT`.
- Foreign key: `run_id TEXT NOT NULL REFERENCES digest_runs(run_id) ON DELETE CASCADE`.
- Columns: `delivery_id`, `run_id`, `channel TEXT NOT NULL`,
  `status TEXT NOT NULL`, `attempted_at TEXT NOT NULL`, `delivered_at TEXT`,
  `error_category TEXT`.
- Indexes: no explicit secondary index on `run_id` or status.

### `chat_messages`

- Purpose: Personal Agent conversation history, not email evidence.
- Created by: `backend/app/personal_agent/storage.py:20-33`.
- Primary key: `message_id TEXT PRIMARY KEY`.
- Columns: `message_id`, `conversation_id TEXT NOT NULL`,
  `direction TEXT NOT NULL`, `sender_id TEXT NOT NULL`, `role TEXT NOT NULL`,
  `text TEXT NOT NULL`, `timestamp TEXT NOT NULL`, `provider TEXT NOT NULL`.
- Foreign keys/indexes: none; no explicit index on conversation or timestamp.
- Writes: `save_incoming()` and `save_outgoing()` use `INSERT OR IGNORE`.
- Relationship to email: none. Outbound `/update` text may contain digest
  summaries, but there is no foreign key linking that chat row to a digest run or
  email set.

No table currently stores raw provider messages, MIME parts, attachments,
classification runs, action transitions, thread aggregates, or digest item
membership.

## 5. Current source of truth

```text
External provider payload
        │ source evidence (temporary)
        ▼
NormalizedEmail
        │ selected snapshot persisted in emails
        ▼
emails table  ──────────────── source snapshot
        │
        ├── classifications  ─ latest derived interpretation
        ├── action_state      ─ current derived/mutable status
        └── digest_runs       ─ rendered aggregate snapshots
              └── delivery_attempts

PersonalChatStore
        └── chat_messages     conversation history, no email FK
```

The canonical persisted representation of the email is the `emails` row, keyed
by `provider:account:id`. It is not the raw Gmail payload and it is not the
`DigestItem`; `DigestItem` is a deliberately reduced rendering model. The
classification is persisted separately in `classifications`, but only one row
per email exists.

The JSON `state.json` path is a separate seen-ID index, not a second evidence
store. It cannot answer content/history questions.

## 6. Classification history

`SQLiteStore.upsert_classification()` inserts or updates by the same `email_key`
primary key. The stored fields are:

- priority (`high`, `medium`, `low`);
- `requires_action` Boolean stored as integer;
- deterministic/LLM `reason`;
- optional `matched_rule`;
- optional `suggested_action`;
- classifier/provider label (`provider`);
- `model_id`;
- latest `classified_at`.

There is no confidence field, prompt hash, policy version, schema version,
classifier run ID, fallback flag, latency, request ID, token usage, or raw model
response. The `provider` value can be `kimi_offline_replay`, `kimi`, or
`rule_fallback` in the current MVP path, but it is not a normalized run record.

`run_mvp.py` skips messages for which `classification_exists()` is already true,
so normal repeated runs do not even create a new classification attempt. If a
caller explicitly upserts a new result, the previous result is overwritten.

**Can classification from one month ago be reconstructed?** No. At best, the
current row shows the latest reason/provider/model and timestamp. Prior priority,
action flag, reason, policy, and model outputs are not retained. Evaluation run
artifacts under `evaluation_runs/` are separate synthetic evaluation artifacts,
not production classification history.

## 7. Action lifecycle

An action row is created inside `SQLiteStore.upsert_classification()` whenever a
classification is persisted. The code writes `status = 'open'` when
`classification.requires_action` is true and `status = 'closed'` otherwise.
The logical action identity is the email composite key, not a separate action
ID. This is email-level, not thread-level.

Current supported values in application code are only `open` and `closed`.
`EmailAgentService.get_action_items()` does not query `action_state`; it reloads
classified email buckets and filters `ClassificationResult.requires_action` for
high and medium items. `/waiting` is an explicit “not implemented” response in
`MessageRouter.route()`.

There are no resolved/dismissed actors, transition timestamps, transition
reasons, reopen operations, action comments, or many-emails-to-one-action
relationships. Reclassification can change the current action state, but that
change is not historical.

**Can the lifecycle from creation to resolution be reconstructed?** No. The
database has only the latest status and `updated_at`, and no application path
records a user resolution or state transition.

## 8. Thread and conversation history

Gmail normalization preserves `message.threadId` in `NormalizedEmail.thread_id`
and then `emails.thread_id`. `DigestItem` also carries the opaque thread ID.
There is no thread table, thread foreign key, thread participant set, subject
normalization, `In-Reply-To`, `References`, latest-message marker, thread action
state, or thread summary.

`SQLiteStore.load_classified_buckets()` orders rows by `e.received_at ASC,
e.email_key ASC`, not by `thread_id`. The classifier and digest operate on each
email independently. No code groups emails by thread or chooses a latest
message.

**Can five messages in one Gmail thread be reconstructed chronologically?**
Only partially and conditionally. If all five messages were fetched and passed
normalization, their current bodies, timestamps, IDs, and opaque common
`thread_id` can be queried from `emails` and sorted by `received_at`. However:

- Gmail pagination/query/max-result boundaries may mean not all messages were
  ingested;
- raw headers and MIME alternatives are gone;
- no thread-level ordering/relationship metadata is stored;
- messages can be skipped by the classification-exists gate;
- there is no thread-level state or history.

The current reasoning level is individual-email level, not thread level.

## 9. Account and provider identity

`NormalizedEmail.account` comes from `GMAIL_ACCOUNT_NAME` for Gmail and from the
sample fixture for sample data. `NormalizedEmail.provider` is supplied by the
connector. `email_key()` combines all three as:

```text
provider:account:id
```

This means two accounts using the same provider-specific message ID can coexist
if their `account` labels differ; two providers can also coexist because
`provider` is included. The `emails.email_key` primary key and the JSON
seen-state key use this same logical identity.

Important limitations:

- account is a configured string, not a separate account table or immutable
  provider account identifier;
- changing the configured Gmail account label can make the same provider
  message look like a new identity;
- Gmail uses `userId='me'` for retrieval, so account separation relies on the
  configured account label and separate connector runs;
- `thread_id` is not part of the email key, so thread IDs can safely repeat
  across accounts only because the containing email key is account-scoped;
- Outlook is explicitly unimplemented and does not currently provide a second
  normalized provider path.

**Can two accounts safely contain the same provider message ID?** Yes, if and
only if the configured account labels are distinct and stable. The current
composite key prevents a direct collision, but it does not validate that the
labels identify real accounts.

## 10. Deduplication and idempotency

There are two mechanisms:

### SQLite MVP

1. `run_mvp` asks `classification_exists(email)` using the composite key.
2. Existing classified emails are skipped before `upsert_email`, so no evidence
   refresh or reclassification occurs.
3. New/unclassified emails use `upsert_email`; duplicate email rows update
   sender, recipients, subject, timestamp, body, labels, attachment flag, and
   thread ID, while retaining the original `first_seen_at` and replacing
   `updated_at`.
4. `upsert_classification` replaces the current classification and action state.

This is a mixture: email evidence is mutable-upserted, classification/action
state is mutable-overwritten, and the first-seen timestamp is retained.

### Legacy JSON path

`storage.state_store` checks and appends the composite identity to
`seen_email_ids`. The JSON list is append-only in normal operation, but it stores
no message evidence. A malformed/missing JSON file falls back to an empty state.

Neither mechanism is a general event log. The Gmail connector itself does not
persist a provider cursor or ingestion event in SQLite.

## 11. Evidence loss table

| Evidence / field | Available at ingestion? | Persisted? | Historical? | Recoverable from current DB? | Potential problem |
|---|---:|---:|---:|---:|---|
| Provider message ID | Yes | Yes, `emails.id` | Current only | Yes | No ingestion-event history. |
| Thread ID | Gmail when supplied | Yes, `emails.thread_id` | Current only | Yes | No thread metadata or grouping. |
| Account | Yes | Yes | Current only | Yes | Configured label, not immutable account identity. |
| Provider | Yes | Yes | Current only | Yes | No provider payload metadata. |
| Sender name/email | Yes | Yes | Current only | Yes | Header history and original formatting lost. |
| Recipients | Yes | JSON list | Current only | Yes | Only normalized addresses; raw header lost. |
| Subject | Yes | Yes | Current only | Yes | No subject/header history. |
| Received timestamp | Yes | Yes UTC string | Current only | Yes | No provider event/update timestamps beyond normalized source time. |
| Plain-text body | Often | In `emails.body` if selected | Current only | Partially | May be replaced by HTML or snippet fallback; no alternative part. |
| HTML body | Sometimes | Only if it was selected as the single body | Current only | Partially | No separate HTML field; raw MIME/markup context lost. |
| MIME headers/parts | Yes in provider payload | No | No | No | `From`, `To`, `Date`, disposition, and MIME tree are collapsed. |
| Attachments | Boolean evidence | `has_attachments` only | No | Boolean only | Filename, MIME type, size, IDs, and bytes discarded. |
| Labels | Gmail/sample | JSON list | No | Current list | Label changes are not historical. |
| Classification | Yes after classification | Latest row | No | Latest only | Prior results/prompt/model decision unavailable. |
| Classification reason | Yes | Latest `reason` | No | Latest only | No evidence snapshot/version. |
| Classification version | Not represented | No | No | No | No prompt/policy/schema hash. |
| Action state | Derived on classification | Latest `action_state` | No | Current row | Not used by `/action`; no transition history. |
| Action transitions | Not recorded | No | No | No | Cannot reconstruct creation/resolution/reopen. |
| Digest inclusion | Used while building digest | Aggregate rendered text only | Per run text only | Not reliably | No digest-item join; text omits stable IDs. |
| Delivery outcome | Yes at delivery | `delivery_attempts` | Per attempt row | Yes | Linked to digest run, not email membership. |

Permanent loss occurs at Gmail normalization (raw payload/MIME/header/attachment
detail), at the digest projection (body/recipients/labels/provider-account), at
classification upsert (prior interpretations), at action-state upsert (prior
transitions), and in the legacy JSON path (everything except identity keys).

## 12. Retrieval-readiness audit

The following assumes the email has been successfully ingested into the SQLite
`emails` table. The repository currently exposes no general search API; “SQL
could answer” means a future/manual query over today’s tables, not a supported
user command.

| Question | Status | Current data usable | Missing / limitation | SQL vs search vs semantic value |
|---|---|---|---|---|
| What emails did Microsoft send me last month? | PARTIAL | `from_name`, `from_email`, `subject`, `received_at`, body, provider/account. | No search service; sender identity may require domain/name conventions; only retained ingested messages. | SQL date/sender filters could answer; ordinary indexed/FTS text search would improve scale; semantic retrieval is not required for exact sender/date. |
| Who contacted me about internships in the last 60 days? | PARTIAL | Sender, subject, body, timestamp. | No query interface and no guaranteed category extraction. | SQL plus lexical matching could answer; semantic retrieval helps varied wording but is not necessary for exact phrases. |
| Which emails currently require action? | YES (current snapshot) | `EmailAgentService.get_action_items()` reads current classified buckets and filters `requires_action`. | It is classification state, not user-confirmed resolution; action_state table is not consulted. | Existing SQLite/service logic answers. |
| What unresolved actions are older than one week? | PARTIAL | `emails.received_at`, current `requires_action`, `action_state.updated_at`. | No service query; no action creation timestamp or transition history; “unresolved” is inferred from current classifier state. | SQL can approximate; a history/action model is needed for reliable age/lifecycle semantics. |
| What has happened in this email thread over time? | PARTIAL | Current email rows, `thread_id`, body, sender, timestamp if all messages were ingested. | No thread grouping, complete-message guarantee, raw headers, or thread events. | SQL grouping/sorting could provide a basic chronology; thread materialization/search would improve; semantic retrieval is optional later. |
| What did this professor previously tell me? | PARTIAL | Sender/body/subject/timestamps for retained messages. | No history query and no guarantee all old messages remain; no raw HTML/attachments. | SQL/lexical search could answer exact retained text; semantic retrieval helps paraphrases. |
| When did this action first become urgent? | NO | Current latest classification and email `first_seen_at`. | No classification history or action-transition timestamp; `first_seen_at` is not urgency onset. | SQL cannot recover missing events. |
| Which emails mention sponsorship? | PARTIAL | Current `subject` and selected `body`. | No search API/index; only emails retained in the local snapshot. | SQL `LIKE` works; FTS would be useful at scale; embeddings are unnecessary for exact term search. |
| Find emails discussing Cursor. | PARTIAL | Current body/subject text. | Same search/interface and body-format limitations. | SQL/FTS appropriate; semantic search only for related concepts. |
| Where did someone mention a deadline extension? | PARTIAL | Current body/subject/timestamp/sender. | No lexical search command; old or HTML-only context may be missing. | SQL/FTS can answer retained exact wording; semantic retrieval may help paraphrases. |
| Someone contacted me about something similar to AI infrastructure. Who was it? | NO / PARTIAL | Sender/body may contain exact terms if retained. | No semantic index, embeddings, or retrieval layer; no category is persisted outside free-form classification. | SQL/FTS can find exact terms; semantic retrieval would add value for conceptual similarity. |
| Have I received emails about projects related to autonomous agents? | PARTIAL for exact terms, NO for semantic similarity | Body/subject and timestamps are retained. | No semantic representation or history query; classifier keyword fields are not a topic index. | SQL/FTS for exact terms; semantic retrieval eventually useful for related wording. |

## 13. Existing search/retrieval functionality

Repository search found no production implementation of:

- email search API or search service;
- SQLite FTS5 or other full-text virtual table;
- embeddings or vector storage;
- RAG pipeline, semantic retrieval, or history lookup service.

The words `search`, `retrieval`, and `history` occur in evaluation diagnostics,
documentation, and the Personal Agent chat-history storage seam, not in an email
retrieval implementation. `backend/app/evaluation/dataset_audit.py` performs
synthetic dataset lexical/near-duplicate diagnostics; it does not search user
email. `backend/app/evaluation/compare_runs.py` compares saved evaluator
artifacts; it is not email retrieval.

The only current query-like behavior is direct SQLite loading in
`SQLiteStore.load_classified_buckets()` and `PersonalChatStore.list_messages()`.

## 14. Personal Agent dependency on persistence

`backend/app/personal_agent/service.py` is the exact email boundary used by the
router:

- `/update` and `/today` call `EmailAgentService.get_today_update()`, which calls
  `get_digest()`, opens `SQLiteStore`, loads all current classified rows through
  `load_classified_buckets()`, builds a digest, and renders text.
- `/action` calls `get_action_items()`, loads the same current classified rows,
  takes only high and medium bucket entries whose current
  `ClassificationResult.requires_action` is true, and prints subject plus
  suggested action.
- `/waiting` is handled by `MessageRouter.route()` as a fixed
  “Waiting-state lifecycle is not implemented yet” response; it performs no DB
  query.
- `/help` returns static command text.
- Non-command text goes to the `ChatAgent` protocol. The current iLink runner
  composes `MockChatAgent`; it does not provide email evidence or retrieval to
  free-text chat.

`PersonalChatStore` does persist inbound/outbound message text and timestamps,
but it has no relationship to `emails`, `classifications`, `digest_runs`, or
`delivery_attempts`. A chat row containing an `/update` response therefore does
not identify which emails produced it.

## 15. Persistence categories

### A. Source evidence

The `emails` table is the normalized source snapshot: IDs, account/provider,
sender, recipients, subject, selected body, UTC received time, labels, Boolean
attachment evidence, and thread ID. It is already partly derived from Gmail
because the raw payload and MIME tree are gone.

### B. Derived interpretation

The `classifications` table stores rule/LLM output. `digest_runs` stores an
aggregate/rendered interpretation. `delivery_attempts` stores delivery
metadata. These are not source evidence.

### C. Mutable application state

`action_state` is current derived state keyed to an email. `emails.updated_at`
and the mutable current classification are snapshot-update timestamps. The
JSON `state.json` seen-ID list is ingestion bookkeeping. `chat_messages` is
conversation history, but not linked to email evidence or digest membership.

The main mixing problem is that `action_state` duplicates the classification
action Boolean but is not consumed by the Personal Agent, while the absence of
an explicit relation between digest/chat records and source email rows makes
derived outputs difficult to audit.

## 16. Schema evolution and migrations

`SQLiteStore` declares `SCHEMA_VERSION = "1"` and writes a `schema_meta` row,
but there is no version comparison, migration registry, `ALTER TABLE`, or
rollback path. Every startup executes `CREATE TABLE IF NOT EXISTS`; this does
not add newly required columns to an existing database. `PersonalChatStore`
has its own unversioned `CREATE TABLE IF NOT EXISTS chat_messages` statement.

Adding history fields/tables later would therefore require an explicit migration
strategy or a carefully handled compatibility bootstrap. As written, changing
the `CREATE TABLE` SQL alone would leave existing canonical databases unchanged
and cause runtime failures if new code assumes absent columns. The current
schema version marker is not sufficient to safely evolve the database.

## 17. Tests and evaluation coverage

Current tests provide useful component coverage:

- `backend/tests/test_normalized_email.py` covers model validation, UTC
  normalization, Gmail timestamp/address/thread parsing, fixture normalization,
  and compatibility serialization.
- `backend/tests/test_gmail_parser.py` and `test_gmail_connector.py` cover
  recursive MIME parsing, attachment Boolean behavior, pagination, malformed
  parts, and connector failure isolation.
- `backend/tests/test_rule_classifier.py` and
  `test_structured_llm_classifier.py` cover deterministic/structured
  classification contracts, fallback, and non-mutation.
- `backend/tests/test_digest_generator.py` covers typed digest counts/order and
  body exclusion.
- `backend/tests/test_mvp.py` verifies sample SQLite persistence counts,
  delivery, and that the second run skips already classified emails.
- `backend/tests/test_personal_agent.py`, `test_weixin_ilink.py`, and
  `test_personal_agent_baseline.py` cover EmailAgentService/router integration,
  chat persistence, iLink behavior, canonical DB bootstrap, and status
  redaction.

Important gaps have no direct tests: raw evidence retention, exact round-trip of
all email fields, duplicate updates to immutable/current columns,
classification overwrite/history behavior, action-state transitions, thread
grouping/chronology, digest membership, multiple-account collision scenarios,
legacy JSON-vs-SQLite divergence, migration behavior, and SQL/search queries
over stored evidence.

## 18. Evidence-retention diagram

```text
Gmail API full message
  │ payload, MIME tree, headers, raw attachment references
  │  (not persisted)
  ▼
gmail_parser.convert_gmail_message_to_email()
  │ id/account/provider/from/to/subject/UTC time/one body/labels/
  │ has_attachments/thread_id
  ▼
NormalizedEmail
  │
  ├──────────────► legacy main.py state path
  │                  state_adapter -> {provider, account, id} only
  │                  state.json -> seen_email_ids only
  │                  LOSS: all content and interpretation
  │
  └──────────────► SQLiteStore.upsert_email()
                     emails: normalized current snapshot
                       │
                       ├── classifications: latest derived result only
                       │     LOSS: prior model/policy decisions
                       ├── action_state: latest open/closed only
                       │     LOSS: transitions/resolution history
                       └── digest_runs: aggregate rendered snapshot
                             LOSS: item membership/body/structured provenance

PersonalAgentRuntime
  └── chat_messages: inbound/outbound conversation text
      LOSS: no relation to source email or digest run
```

## 19. Findings by priority

### Already sufficient

- Stable composite identity `provider:account:id` exists for current email
  snapshots.
- Normalized sender, recipient, subject, UTC timestamp, selected body,
  attachment Boolean, labels, and Gmail thread ID are persisted.
- Current classification and action-required state can support `/update` and
  `/action` for retained messages.
- Digest and delivery run metadata are retained sufficiently to inspect aggregate
  local delivery outcomes.
- Personal chat messages are persisted in the canonical SQLite file for a
  future history layer, although they are not linked to email evidence.

### Missing but important for a History Layer

- Immutable ingestion/evidence records or equivalent raw/normalized history.
- Separate plain/HTML/raw body and attachment metadata policy.
- Classification-run history with policy/model/prompt provenance.
- Explicit action identity and transition history.
- Thread membership/history model and complete chronological retrieval.
- Digest item membership/provenance links.
- A single production persistence path (the legacy JSON path remains).
- Versioned schema migrations.
- Search/query boundary over retained evidence.

### Nice to have

- Secondary indexes for provider/account/time/thread/action queries.
- Structured sender/domain normalization beyond current strings.
- Retained Gmail labels/events as time-varying state.
- Explicit link between Personal Agent outbound messages and digest runs.
- Test fixtures for database round trips and multi-account duplicates.

### Deferred

- Embeddings, vector database, semantic retrieval, and hybrid RAG.
- Multi-user tenancy/authentication.
- Cloud deployment, scheduling infrastructure, and provider expansion.
- Autonomous action execution and broad chat-agent tools.

## 20. Design questions before changing the schema

1. Should normalized source evidence be immutable after first ingestion, or may
   provider refreshes update the same email snapshot?
2. Should the raw Gmail payload be retained, or should the History Layer retain
   a safer structured MIME/header/attachment projection instead?
3. Should plain text, HTML, and snippet fallback be stored as separate evidence
   fields so later retrieval can choose the appropriate representation?
4. What attachment metadata, if any, is safe and useful to retain without
   storing attachment contents?
5. Should classification runs be append-only, including provider/model/prompt
   policy provenance and fallback status?
6. Should action transitions have their own event table, and what user/system
   operations count as resolve, dismiss, reopen, or supersede?
7. Should action identity remain email-level, or should multiple messages in one
   thread contribute to one action?
8. Should thread reconstruction be based on provider `thread_id` alone, or also
   retain message headers/ordering metadata?
9. Should digest runs store explicit email membership and classification snapshot
   references so a historical digest can be reconstructed exactly?
10. Which query boundary should be guaranteed first: structured SQL filters,
    lexical/full-text search, or a provider-neutral retrieval service?

## 21. Audit conclusion

The current repository is ready for basic current-state SQL inspection of
normalized emails and latest classifications, but not for reliable historical
reasoning. The data model is a useful MVP snapshot plus mutable interpretation,
not an evidence ledger. The next design discussion should resolve immutability,
body/attachment retention, classification/action history, thread semantics,
digest provenance, and schema migration policy before any retrieval technology
is selected.

---

# Outbound / Sent Mail and Conversation Visibility Audit

This section audits whether the current agent can observe messages sent by the
authenticated user and use them as conversation evidence. It is intentionally an
audit only: no runtime, schema, query, connector, test, or prompt was changed for
this section.

## 22. Current Gmail ingestion query

The normal Gmail path is `connectors.email_loader.get_connector_loader()` followed
by `connectors.gmail_connector.load_gmail_emails()`.

`load_gmail_emails()` calls `_list_messages_page()`, which invokes:

```python
service.users().messages().list(
    userId="me",
    maxResults=<remaining total limit>,
    q=GMAIL_QUERY,
    pageToken=<optional nextPageToken>,
).execute()
```

The implementation is in
`backend/app/connectors/gmail_connector.py:_list_messages_page()` and
`load_gmail_emails()`. It does not pass `labelIds`, `includeSpamTrash`, an
unread/read filter, or a separate `SENT` filter. Pagination follows
`nextPageToken`; `GMAIL_MAX_RESULTS` is a total detail-request cap, not a
per-page multiplier. A repeated token stops the loop, and a message-level fetch
or normalization error is isolated.

When Gmail is enabled, `backend/app/config.py` defaults `GMAIL_QUERY` to:

```text
in:inbox newer_than:2d
```

The query is configurable through `.env`, but the normal default explicitly
restricts results to Inbox messages. The current code does not read unread state
and does not explicitly include archived mail, Sent mail, Spam, or Trash. Because
`messages.list` applies its `q` search to the mailbox, a message that only has
the Sent system label is not returned by the default `in:inbox` query.

### Direct answer: would a normal user-sent Gmail message be returned?

**No, not under the current default normal Gmail ingestion path.** A message sent
by the user normally appears in Gmail's Sent mailbox rather than Inbox, and the
configured default query is `in:inbox newer_than:2d`. It could be returned only if
the configured query were changed to include it (or if the message also matched
the Inbox query for an unusual mailbox state). The connector has no separate
Sent ingestion path today.

The diagnostic
`backend/app/connectors/gmail_smoke_test.py:list_recent_messages()` is not the
normal ingestion path. It calls `messages.list` with only `userId` and
`maxResults`, but it is a manual count-only smoke test and does not normalize or
persist anything.

## 23. Gmail capability versus current implementation

The current OAuth scope in
`backend/app/connectors/gmail_auth.py:SCOPES` is
`https://www.googleapis.com/auth/gmail.readonly`. Gmail's official API supports
mailbox message listing with a search `q`, label filters, and page tokens, and a
full message fetch through `users.messages.get`. The API's message resource
contains an immutable message `id`, a `threadId`, `labelIds`, `internalDate`,
and parsed MIME `payload` fields. See the official
[messages.list reference](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.messages/list),
[messages resource](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.messages),
and [read-only thread-get reference](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.threads/get).

The API also has a separate `users.threads.get` operation. A Thread response
contains a `messages[]` collection, and Google's thread guide describes it as a
way to retrieve all messages in a conversation in order. See
[Manage threads](https://developers.google.com/workspace/gmail/api/guides/threads).
Therefore Gmail provider capability is sufficient, subject to authorization and
query selection, to retrieve Sent messages, retrieve a specific thread, and obtain
inbound and outbound messages that Gmail has grouped into that thread. These
capabilities are **not called by the current connector**: it only lists message
references and calls `users.messages.get` for each selected reference.

Current repository identifiers that could support a future hydration path are:

| Provider fact | Current availability | Current use |
|---|---|---|
| Gmail message `id` | Available from list/detail payload | `NormalizedEmail.id`; dedup key component |
| Gmail `threadId` | Available from detail payload | `NormalizedEmail.thread_id` and `emails.thread_id` |
| Gmail `labelIds` | Available from detail payload | `NormalizedEmail.labels`; not used for direction |
| MIME headers/body | Available from `format="full"` detail fetch | Selected `From`, `To`, `Subject`, `Date`, body only |
| RFC reply headers (`Message-ID`, `In-Reply-To`, `References`) | Present in the provider payload when supplied by Gmail | Not extracted by the parser |
| Full thread message list | Provider capability via `threads.get` | No current repository call |

The source code must not treat `threadId` as a provider-neutral conversation
identity. It is useful Gmail evidence only; Outlook's conversation identifiers
and RFC headers would need a separate normalization mapping later.

## 24. Directionality in `NormalizedEmail`

`backend/app/models/normalized_email.py:NormalizedEmail` has no `direction`
field and no equivalent inbound/outbound enum. Its fields are:

```text
id, account, provider, from_name, from_email, to, subject, received_at,
body, has_attachments, thread_id, labels
```

Possible clues for an ingested Sent message would be:

- `from_email` matching the authenticated account's address;
- `to` containing external recipients;
- a Gmail `SENT` value in `labels`;
- provider-specific message metadata;
- RFC headers such as `From`, `To`, `Message-ID`, `In-Reply-To`, and `References`.

The current model does not store the authenticated account's actual email
address, only a configured account label (`GMAIL_ACCOUNT_NAME`), and it does not
store provider-specific headers. Labels are retained as a generic list but are
not interpreted by the classifier, storage layer, or `EmailAgentService`.

### Direct answer: could downstream code reliably recognize outbound today?

**No.** A consumer might heuristically inspect `from_email` or `labels`, but the
model has no explicit direction contract and no authoritative account-address
identity. Such an inference would be provider-specific and can fail for aliases,
delegated accounts, imported mail, or messages where labels/headers are not
available. The current downstream modules do not perform that inference.

## 25. Gmail parser behavior if a Sent message were supplied

`backend/app/connectors/gmail_parser.py:convert_gmail_message_to_email()` is
not explicitly inbound-only. It requires a message `id`, parses the `From`
header with `email.utils.parseaddr`, accepts any non-empty sender address, and
reads `To`, `Subject`, the recursive MIME body, `labelIds`, `threadId`, and
`internalDate`/`Date`. It constructs the same `NormalizedEmail` regardless of
whether the sender is external or the authenticated user.

The parser therefore has this behavior:

| Field/evidence | Sent-message handling today |
|---|---|
| `From` | Parsed as the sender; the user's own address is accepted |
| `To` | Parsed into `NormalizedEmail.to`; `Cc` is not read |
| `Subject` | Preserved |
| Body | Recursive plain-text/HTML selection, snippet fallback |
| `threadId` | Preserved as an opaque string when present |
| `labelIds` | Preserved as strings, including any provider label values |
| Timestamp | `internalDate` preferred, RFC `Date` fallback, UTC normalized |
| Message ID | Required and preserved |
| Direction | Not computed or stored |

Thus parsing is direction-agnostic; **message selection is currently
inbound/inbox-scoped**. The parser also discards Cc, Bcc, all non-selected MIME
parts, raw headers, RFC reply headers, and raw provider payload data. A supplied
Sent message would pass normalization if it has a valid sender and timestamp,
but it would look like an ordinary email to every downstream consumer.

## 26. Outlook and sample paths

`backend/app/connectors/outlook_connector.py:load_outlook_emails()` returns an
empty list and is not a production connector. `backend/app/connectors/email_loader.py`
explicitly raises `NotImplementedError` when `outlook` is selected. There is no
Outlook Sent Items retrieval, conversation ID handling, or user-reply evidence in
the current runtime.

`backend/app/connectors/sample_connector.py:load_emails()` loads isolated JSON
records from `backend/data/sample_emails.json`. The fixture records are inbound-
shaped messages addressed to the user; they do not contain outbound/user-authored
messages, reply chains, or populated thread IDs in the inspected data. They are
therefore not a conversation-history test fixture and can hide the current Sent
visibility limitation.

## 27. Persistence compatibility for hypothetical outbound mail

An outbound message that is manually normalized into a valid `NormalizedEmail`
could be stored by `backend/app/storage/sqlite_store.py:SQLiteStore.upsert_email()`.
The `emails` table accepts sender, recipients, subject, body, timestamp,
attachments, labels, and nullable `thread_id` without an inbound-only constraint.
The composite key is generated by `email_key()` as:

```text
provider:account:id
```

Consequences:

1. **Could it be persisted?** Yes, if it satisfies the current sender/timestamp
   validation and has a provider message ID.
2. **Would it be distinguishable from inbound?** No reliable application-level
   distinction exists. A `SENT` label might be present, but no code interprets it
   and no direction field is stored.
3. **Could inbound and outbound coexist in one thread?** Yes, if they have
   distinct provider message IDs and the same opaque `thread_id`; the table has
   no thread uniqueness constraint. They would still be treated as independent
   email rows.
4. **Could rough chronology be reconstructed?** Yes, by sorting stored rows by
   `received_at` (and the existing `email_key` tie-breaker in
   `SQLiteStore.load_classified_buckets()`). This is only an approximation of
   conversation chronology because sent-event timestamps, received timestamps,
   update history, and reply relationships are not separately modeled.
5. **What remains missing?** Direction, account email identity, Cc/Bcc, RFC
   message/reply headers, raw/HTML evidence, provider event history, explicit
   parent/child relationships, and action linkage.

`SQLiteStore.upsert_email()` is a mutable snapshot upsert: it preserves
`first_seen_at` but updates body, recipients, labels, timestamp, thread ID, and
`updated_at` on conflict. It does not record whether a row was initially
received or sent.

## 28. Deduplication and idempotency for Sent mail

`email_key()` applies the same identity rule to every `NormalizedEmail`, so the
same provider/account/message ID deduplicates correctly whether the message is
inbound or outbound. `upsert_email()` updates the existing row rather than
inserting a second row. If the same provider message ID is seen under a different
`account` value, it produces a different key and can create a duplicate.

The SQLite MVP runner in `backend/app/run_mvp.py:run_mvp()` skips an email when
`classification_exists(email)` is already true. Therefore a repeated message
does not normally reclassify or refresh its persisted evidence in that runner.
If a caller directly invokes `upsert_email()`, evidence fields are updated, but
classification remains whatever is currently in `classifications` until an
explicit classification upsert occurs. The legacy JSON path in
`backend/app/storage/state_store.py` tracks only `provider:account:id` in
`seen_email_ids`; it has no direction or conversation behavior.

Persistence is consequently a mixture: identity is idempotent, evidence is a
mutable latest snapshot, and classification/action are separate mutable rows.

## 29. Downstream assumptions and risks

### Classification

`backend/app/classifiers/rule_classifier.py:classify_email()` concatenates
sender, subject, and body and applies substring keyword precedence. It has no
direction check. A sent reply containing quoted text such as “please reply” or
“deadline” could be classified as high/actionable even though it is authored by
the user. The structured classifier in
`backend/app/llm/structured_classifier.py:StructuredLLMClassifier` likewise
receives no direction signal and cannot distinguish a sent reply from an inbound
request.

### Digest and `/update`

`backend/app/digest/digest_generator.py:build_digest()` buckets every classified
row and `render_digest_text()` renders high/medium details. If Sent messages were
ingested and classified, they would be eligible for the same digest and could be
shown as incoming-looking items. `EmailAgentService.get_digest()` in
`backend/app/personal_agent/service.py` loads all current classified rows from
SQLite and does not filter by direction or Gmail labels.

### `/action` and current action state

`EmailAgentService.get_action_items()` filters current high/medium
`ClassificationResult.requires_action` values. It does not query the
`action_state` table, and `action_state` has only one `open`/`closed` row per
email. There is no “user replied”, “waiting”, “resolved by reply”, or thread-level
state transition. Ingesting a sent reply would not close or supersede the earlier
inbound action automatically.

### Direct answer: could a sent reply be mis-handled?

**Yes.** Starting Sent ingestion without a direction and relationship boundary
could:

- classify the user's own reply using inbound keyword rules;
- include it in `/update` and current digest output;
- create a new action row if its text triggers `requires_action`;
- leave the original “reply with availability” action open because no code links
  the outbound row to that earlier action.

## 30. Can today's Agent know that the user replied?

**NO.** For the scenario:

```text
Recruiter: Please send your availability.
User:      Tuesday afternoon works.
```

the normal Gmail query does not fetch the user's Sent message. Even if the reply
were manually supplied or the query changed, the following boundaries still
prevent reliable recognition:

1. **Provider query:** current default `in:inbox` omits the Sent message.
2. **Normalization:** no direction, account-address identity, or RFC reply-header
   fields are retained.
3. **Persistence:** rows are keyed by message identity, not linked as a reply to
   an existing action/thread event; `thread_id` is only an opaque column.
4. **Classification/action:** action state is recomputed per email and current
   `/action` filters classifications rather than reply evidence.

Could the Agent incorrectly continue showing “Reply with availability” after the
user replied? **Yes.** That earlier inbound row remains classified as requiring
action, and there is no outbound observation or transition rule to close it.

## 31. Future retrieval approaches: current reuse only

This audit does not select an architecture, but the repository has different
reuse points for the two plausible approaches.

### Option A — continuous Inbox + Sent ingestion

Reusable code:

- `GmailConnectorError`, pagination, per-message isolation, and bounded detail
  fetches in `gmail_connector.py`;
- recursive MIME normalization in `gmail_parser.py`;
- `NormalizedEmail` and `SQLiteStore.upsert_email()`;
- existing classification/digest orchestration as a starting point.

Provider-specific work still required would include query/label selection for
Sent, direction extraction, account-address resolution, retention of reply
headers, and a provider-neutral direction/conversation boundary. The current
single-message classifier and action state must not be allowed to interpret
outbound rows as ordinary inbound requests without an explicit policy.

### Option B — on-demand/full-thread hydration

Reusable code:

- persisted Gmail `thread_id` from `NormalizedEmail`/`emails`;
- Gmail authentication and read-only scope;
- the existing Gmail parser for each message returned by a thread fetch;
- SQLite upsert and current chronology ordering as a temporary storage path.

Provider-specific work would include a `threads.get` connector operation,
normalizing every message in the thread, retaining direction/reply metadata, and
mapping provider conversation hints to a future internal conversation model. This
approach still needs a way to discover the relevant thread and must not assume
that every provider offers Gmail-compatible threading.

## 32. Provider-neutral conversation evidence requirements

The current facts can be classified as follows:

| Concept | Current status | Audit implication |
|---|---|---|
| Provider message identity | Already available (`provider`, `account`, `id`) | Usable as source identity, but account identity is a configured label |
| Mail account identity | Partially available (`NormalizedEmail.account`) | Not the actual authenticated mailbox address; needs a provider-neutral contract later |
| Provider identity | Available (`NormalizedEmail.provider`) | Included in current composite key |
| Sender / recipients / subject / body / timestamp | Available and persisted in `emails` | Current snapshot only; Cc/Bcc and alternate body forms are lost |
| Inbound/outbound direction | Not modeled | Cannot be reliably inferred downstream |
| Provider conversation hint | Partially available as Gmail `thread_id` | Provider-specific evidence, not an application conversation ID |
| RFC `Message-ID` | Provider payload/header may contain it | Currently discarded by `get_header`/normalization |
| `In-Reply-To` / `References` | Provider payload/header may contain them | Currently discarded |
| Account's own sender addresses/aliases | Not modeled | Needed for robust direction inference across aliases/delegation |
| Internal conversation ID | Not modeled | Future application concept, deliberately absent today |
| Event/update timestamps | Not modeled beyond normalized received time and mutable `updated_at` | Cannot reconstruct state/evidence changes |

The minimum provider-neutral evidence appears to require distinct source-message
identity, mailbox/account identity, participants, timestamp, body projection,
explicit direction, and provider conversation/reply hints. This is a requirement
observation, not a schema proposal.

## 33. Gmail-specific dependencies and boundaries

The following are useful provider facts but must not become universal domain
identities:

- Gmail API message IDs (`message["id"]`);
- Gmail `threadId` and `users.threads.get`;
- Gmail system labels such as `INBOX` and `SENT`;
- Gmail `internalDate` epoch milliseconds;
- Gmail `historyId` and Gmail-specific query syntax;
- Gmail MIME payload shape and `labelIds`.

The current `GmailMessageNormalizationError` and parser are correctly isolated
under `connectors/`, but `NormalizedEmail.thread_id` and `labels` expose only
opaque/provider-shaped values. The application currently has no provider-neutral
conversation or direction abstraction. `thread_id` should therefore be treated
as a useful Gmail hint that may later map into an internal conversation, not as
the universal conversation key.

## 34. Final capability table

| Capability | Current Gmail runtime | Gmail provider capability | Current Outlook runtime | Provider-neutral support today |
|---|---|---|---|---|
| Receive inbound email | Yes, default `in:inbox` query | Yes | No (empty/stub) | Partial; connector-specific |
| See user-sent mail | No in normal path | Yes via query/labels or thread retrieval | No | No |
| Identify outbound direction | No | Possible using labels, account identity, headers, and context | No | No explicit contract |
| Retrieve full conversation | No; only selected messages | Yes via `users.threads.get` | No | No; only opaque thread hint |
| Preserve provider conversation hint | Gmail `threadId` retained | Yes | No | Partial, provider-shaped |
| Reconstruct rough chronology | Only for ingested rows, by `received_at` | Thread API can return ordered messages | No | Partial |
| Know user replied | No | Possible after Sent/thread evidence is fetched and linked | No | No |
| Transition action to waiting/resolved | No automatic reply transition | Provider data could support a future rule | No | No; current `action_state` is per-email open/closed |

## 35. Findings

### A. What already works

- Gmail authentication uses read-only scope and the connector has bounded
  pagination/per-message isolation.
- Gmail normalization accepts a message whose sender is the authenticated user;
  it is not intrinsically inbound-only.
- Message IDs, account labels, provider names, selected body text, timestamps,
  labels, and Gmail `threadId` can be persisted in the current SQLite snapshot.
- Gmail itself exposes separate Sent and full-thread retrieval capabilities.

### B. What prevents the Agent from seeing user replies today

- The default `GMAIL_QUERY` is `in:inbox newer_than:2d`, so Sent-only messages are
  not selected.
- There is no outbound direction field or authoritative own-address identity.
- RFC reply headers and provider event metadata are discarded.
- Current persistence has no message-to-message reply relation and no thread/action
  lifecycle linkage.
- `/action` is based on current per-email classification, not user reply evidence.

### C. What is Gmail-specific

`threadId`, `labelIds` (`INBOX`, `SENT`), Gmail query syntax, `internalDate`,
`historyId`, Gmail message IDs, and `users.threads.get` are provider-specific.
They are evidence sources, not universal application concepts.

### D. What can already support a provider-neutral model

The current model already carries provider, configured account identity, stable
provider message ID, participants (limited to From/To), subject, body, timestamp,
attachment Boolean, and an opaque conversation hint. SQLite can store inbound and
outbound-shaped rows with the existing composite identity. These facts provide a
starting evidence projection, but not a reliable conversation model.

### E. What must be solved before Action Lifecycle design

Before defining `waiting`, `replied`, `resolved`, or follow-up behavior, the
system needs an explicit direction policy, own-account/alias identity, provider
message/reply metadata retention, conversation mapping independent of Gmail's
`threadId`, and action-to-conversation/message linkage. Otherwise an action can be
shown as unresolved even after the user has replied, or a sent reply can be
misclassified as a new inbound request.
