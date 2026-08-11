# Personal WeChat iLink local baseline

The direct Tencent iLink transport is the primary Personal WeChat transport.
It is isolated from the core Inbox Agent behind
`PersonalMessagingProvider`; the retired desktop UI experiment is no longer a
supported provider.

## Architecture

```text
Email connectors -> NormalizedEmail -> classification/action state
                                      -> canonical SQLite database
                                      <- EmailAgentService
                                      <- MessageRouter
                                      <- PersonalWeixinIlinkProvider
                                      <-> Tencent iLink
                                      <-> Personal WeChat
```

`PersonalWeixinIlinkProvider` owns only iLink credentials, cursor,
deduplication IDs, owner binding, and conversation context tokens. It does not
choose or open the Inbox database. Runtime composition is centralized in
`personal_agent.bootstrap.build_personal_agent_runtime`.

## Canonical local paths

- SQLite database: `<repo>\backend\data\inbox_agent.sqlite3`
- iLink credentials/session state:
  `<repo>\credentials\personal_wechat_ilink.json`

The credential file is separate from SQLite, written atomically, and ignored by
Git. It contains bearer/session state and is never printed. Both `run_mvp` and
the personal-agent runner use `config.resolve_database_path()`.

Database resolution precedence:

1. `--db-path` explicit override;
2. `INBOX_DB_PATH` from the repository `.env` or process environment (relative
   values are resolved from the repository root);
3. the canonical `backend\data\inbox_agent.sqlite3` default.

## One-time setup

From the repository root:

```powershell
Set-Location .\backend\app
python -m personal_agent.run_weixin_ilink --mode login
python -m personal_agent.run_weixin_ilink --mode bind-owner
```

Scan the QR code with the intended secondary account. While `bind-owner` is
running, send one text message from the intended main account. The first
eligible Tencent `from_user_id` becomes the sole persisted owner and its
`context_token` is stored internally. No reply is sent by the binding command.

If an owner must be changed, preserve QR credentials and clear only ownership:

```powershell
python -m personal_agent.run_weixin_ilink --mode unbind-owner
python -m personal_agent.run_weixin_ilink --mode bind-owner
```

Full credential reset and QR re-authentication remain explicit:

```powershell
python -m personal_agent.run_weixin_ilink --mode clear
python -m personal_agent.run_weixin_ilink --mode login
```

## Normal operation

No database path is required:

```powershell
python -m personal_agent.run_weixin_ilink --mode listen
```

The listener resolves the canonical database, initializes the Inbox and chat
tables, verifies the owner binding, and then starts iLink long polling. Stop
with `Ctrl+C`.

Proactive delivery uses the same database and provider state:

```powershell
python -m personal_agent.run_weixin_ilink --mode proactive
```

It requires a current context token from an authorized inbound message. A
stale context is reported as an iLink session error; receive a fresh owner
message before retrying.

Optional `--db-path` and `--credentials-path` overrides remain available for
tests, isolated development, and debugging. The transport never falls back to
legacy contact-name configuration.

## Status and troubleshooting

The status command is local-only and does not contact Tencent:

```powershell
python -m personal_agent.run_weixin_ilink --mode status
```

It reports credential presence, whether an owner/context/cursor exists, the
resolved database path, database existence, and whether Inbox/chat tables are
initialized. It never prints owner IDs, bot tokens, context tokens, QR values,
or message contents.

## Verification status

Live verified:

- `/help` round trip;
- `/update` through `EmailAgentService`;
- Tencent `getUpdates`, context persistence, and `sendMessage`.

The provider remains text-only and single-owner. Groups, media, links,
downloads, scheduling, automatic re-login, and multi-user operation remain
outside this baseline.
