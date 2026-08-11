# Inbox Operations Agent: Local MVP

## Vertical slice

```text
connector (sample or Gmail)
  -> NormalizedEmail
  -> StructuredLLMClassifier (Kimi K2.6 + v2 policy)
  -> SQLite emails/classifications/action_state
  -> persisted classifications reloaded as ClassificationBuckets
  -> Digest + text renderer
  -> DeliveryProvider (console, file, or optional WeCom webhook)
```

The default demo is offline and uses the sample connector with an injected
Kimi-shaped replay transport. It exercises the same typed request and response
validation boundary without a network call. `--live-kimi` explicitly selects the
real Kimi K2.6 adapter.

## Demo command

From the repository root:

```powershell
Set-Location backend/app
python -m run_mvp --connector sample --delivery console
```

The same command can deliver to a local Markdown file:

```powershell
python -m run_mvp --connector sample --delivery file --output-file ..\data\action_pack.md
```

The command ingests the ten sample messages, classifies them through the Kimi
K2.6-shaped structured boundary, persists records, reloads classifications from
SQLite, builds the digest, and delivers it. No Gmail credentials or Kimi key is
needed for this offline path.

The default database is `backend/data/inbox_agent.sqlite3`. Use `--db-path`
only for an isolated test or temporary run.

For an explicitly live Kimi run, configure the existing Kimi environment and add
`--live-kimi`. This may incur provider usage and is not part of the offline test
suite.

## SQLite schema

The schema is initialized by `storage.sqlite_store.SQLiteStore` and is idempotent:

- `emails`: normalized provider data and stable provider/account/message key;
- `classifications`: latest priority, action flag, explanation, suggested action,
  provider, model, and timestamp;
- `action_state`: `open` or `closed` unresolved-action state;
- `digest_runs`: generated digest metadata and rendered text;
- `delivery_attempts`: channel, status, timestamps, and sanitized error category;
- `schema_meta`: schema version.

SQLite files are local artifacts and should not be committed.

## Delivery channels

`delivery.providers` defines a provider-neutral `DeliveryProvider` boundary.

- `console`: prints the rendered Action Pack;
- `file`: writes Markdown locally;
- `wecom`: sends a text message to an explicitly configured Enterprise WeChat
  group custom-bot webhook.

The local console/file channels are fully verifiable without external accounts.

## WeChat feasibility

The implemented adapter targets **Enterprise WeChat (WeCom) group custom-bot
webhooks**, not personal-WeChat automation. The webhook URL is supplied explicitly
at runtime and is never logged or persisted by the adapter.

Official setup requires a user with permission to add a custom message-push bot to
an Enterprise WeChat group. Tencent's official setup guide says to open the group
management UI, choose message push/custom message push, create the bot, and copy
the resulting webhook; the URL is visible only to its creator:

[Tencent Cloud: 企业微信群机器人获取 Webhook](https://intl.cloud.tencent.com/zh/document/product/1254/78645?lang=zh)

The corresponding Enterprise WeChat developer documentation is:

[Enterprise WeChat developer documentation: 群机器人配置说明](https://developer.work.weixin.qq.com/document/path/91770)

The official application-message route is a different account path requiring an
Enterprise WeChat organization, a self-built application, application ID, corp
credentials/access token, and recipient visibility/permissions:

[Enterprise WeChat developer documentation: 发送应用消息](https://developer.work.weixin.qq.com/document/path/90238)

No webhook or Enterprise WeChat organization credentials are present in the
current environment, so no external WeChat request was made. To unlock the
adapter, create the group bot, copy its webhook, and run:

```powershell
python -m backend.app.run_mvp --connector sample --delivery wecom --wecom-webhook $env:WECOM_WEBHOOK_URL
```

The webhook is a secret and must be supplied through a local secret store or
environment variable, never committed to `.env.example` or logs.

## Deferred work

RAG, embeddings, retrieval, personalization, multi-user authentication, and
cloud deployment are intentionally outside this MVP.
