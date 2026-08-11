# SQLite schema migrations

The local application database is resolved through `config.resolve_database_path`
and normally lives at `backend/data/inbox_agent.sqlite3`. `SQLiteStore.initialize`
opens the database and calls `storage.migrations.runner.ensure_current_schema`.
Personal-agent chat storage uses the same runner, so normal Inbox and Personal
Agent startup paths converge on the same schema bootstrap.

## Version semantics

`CURRENT_SCHEMA_VERSION` in `backend/app/storage/migrations/runner.py` is the
single canonical code version. The `schema_meta` row with key
`schema_version` records the database version as a decimal string. The existing
pre-migration schema is v1; H1 introduced v2, H2 introduced v3, and H3B
introduced the current version v4.

The v1 -> v2 migration is intentionally non-business logic: it ensures the
already-used `chat_messages` table exists for older local databases and adds an
index for the existing `emails.received_at` ordering. It does not add History
Layer fields or change application semantics. The v2 -> v3 migration adds the
provider-neutral email evidence and conversation membership structures; it
preserves existing rows and uses conservative defaults. The v3 -> v4 migration
adds classifier tracking recommendations and the application-owned
`tracked_conversations` table. Details are in
`docs/conversation_evidence_model.md` and `docs/conversation_tracking.md`.

## Startup behavior

1. An empty database receives the known v1 initial schema.
2. Registered forward migrations run one at a time until the current version.
3. Each migration and its version update run in one SQLite transaction.
4. A current database is left unchanged.
5. A database newer than the code fails closed; no downgrade is attempted.
6. Existing tables without recognizable `schema_meta.schema_version`, or with
   invalid metadata, fail closed rather than being guessed or rewritten.

Migration failures roll back the active transaction and leave the prior version
recorded. Underlying exceptions remain available through exception chaining,
while callers receive a concise `DatabaseSchemaError` subclass.

## Adding the next migration

To add the next migration, define one function in
`backend/app/storage/migrations/runner.py` (or move the registry to a dedicated
version module when it grows), then register it by the version it upgrades:

```python
def _migrate_v4_to_v5(connection):
    connection.execute("...")

MIGRATIONS[4] = _migrate_v4_to_v5
CURRENT_SCHEMA_VERSION = 5
```

Keep schema changes out of store methods, use parameterized SQL, and let the
runner record the new version only after the migration succeeds. Migrations are
forward-only; transaction rollback handles a failed attempt, but there is no
automatic destructive downgrade.
