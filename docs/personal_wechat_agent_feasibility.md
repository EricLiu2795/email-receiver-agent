# Personal WeChat Agent Side Experiment

This is deliberately separate from the main Inbox Operations Agent.

```text
Personal messaging provider
  -> IncomingMessage
  -> whitelist-first MessageRouter
      /update /today /action /help
          -> EmailAgentService -> persisted Inbox Agent SQLite state
      other text
          -> ChatAgent seam
  -> OutgoingMessage
  -> provider send
```

The dependency direction is:

```text
personal_agent -> Inbox Agent service/storage
Inbox Agent    -/-> personal_agent
```

## Implemented transport boundary

`personal_agent.providers.base.PersonalMessagingProvider` exposes only typed
`IncomingMessage` and `OutgoingMessage` values. wxauto-specific objects never
reach the router or Inbox Agent service.

The fully tested transport is `MockPersonalMessagingProvider`. The optional
`PersonalWeChatDesktopProvider` lazily imports `wxauto4` only when explicitly
constructed and supports the small safe surface needed here: receive/poll,
whitelisted send, and no contact management, groups, files, links, Moments, or
bulk behavior.

## Upstream wxauto findings

The current upstream documentation describes a Windows UI-automation approach,
not an official WeChat bot API:

- [wxauto installation and environment](https://docs.wxauto.org/docs/install.html)
- [wxauto message/listener examples](https://docs.wxauto.org/docs/example.html)
- [wxauto4 source README](https://github.com/AngeCoo/wxauto-4.0/blob/main/README.md)
- [wxauto limitations and risk notes](https://docs.wxauto.org/docs/issues.html)

The current docs list Windows 10/11 (and selected Windows Server versions),
Python 3.9-3.12, and WeChat 4.1 for the current open-source documentation. The
upstream README/source line also documents a WeChat 4.0.5-specific release. This
disagreement is itself a maintenance risk: the installed desktop version must
match the exact wxauto release.

The documented API surface supports:

- `SendMsg` to a named conversation;
- `GetAllMessage` for current-chat message retrieval;
- `AddListenChat` and `KeepRunning` for listener callbacks;
- listener polling through `GetListenMessage` in the legacy workflow.

The project is Windows-only UI automation. The docs warn that some operations
need the WeChat window active and that minimizing/background operation can slow
or break UI updates. The upstream risk notes also caution against high-frequency
automation, account risk, and non-personal/commercial deployment. We therefore
do not install wxauto automatically or claim official WeChat support.

## Live setup blocker

No desktop WeChat version, logged-in secondary account, or wxauto installation was
verified in this environment. No live personal-WeChat send or receive operation
was attempted.

To unlock a controlled live test:

1. Install a wxauto4 release matching the installed Windows WeChat version.
2. Log in only with the secondary personal WeChat account.
3. Keep the target conversation identity private and configure it locally as
   `PERSONAL_WECHAT_ALLOWED_CONTACT` (or pass `--allowed-contact`).
4. Start with one manual `/help` or `/update` message and no other contacts.
5. Keep the process killable and the WeChat window observable during testing.

The account must not be used for group automation, bulk sends, auto-adds,
Moments, file downloads, link clicks, or arbitrary-contact replies.

## Offline commands

From `backend/app`, first create persisted Inbox Agent state:

```powershell
$db = Join-Path $env:TEMP "personal-agent-demo.sqlite3"
python -m run_mvp --connector sample --db-path $db --delivery file --output-file (Join-Path $env:TEMP "action-pack.md")
```

Deterministic command path (`/update`, no chat LLM call):

```powershell
python -m personal_agent.run_demo --db-path $db --allowed-contact main-account --message "/update"
```

Open-ended path (mock chat agent):

```powershell
python -m personal_agent.run_demo --db-path $db --allowed-contact main-account --message "hello"
```

Unauthorized input is ignored:

```powershell
python -m personal_agent.run_demo --db-path $db --allowed-contact main-account --sender-id stranger --message "/update"
```

Proactive delivery uses the same provider boundary:

```powershell
python -m personal_agent.run_demo --db-path $db --allowed-contact main-account --proactive
```

## Persistence / future RAG seam

`personal_agent.storage.PersonalChatStore` adds:

```text
chat_messages(
    message_id,
    conversation_id,
    direction,
    sender_id,
    role,
    text,
    timestamp,
    provider
)
```

Conversation history is persisted for future retrieval/RAG work. No embeddings,
vector database, indexing, retrieval, or personalization was added.

