# Personal WeChat Transport Audit

Date: 2026-08-10

Status: Historical research audit. The direct iLink provider is now the stable
baseline; the retired desktop UI experiment described in older sections is not
implemented or supported.

Scope: Tencent `openclaw-weixin`, its iLink transport, CowAgent's Weixin channel,
and this repository's `personal_agent` boundary. No QR login, credential
capture, account automation, or live WeChat request was performed.

## 1. Executive conclusion

The repository can implement a small standalone `WeixinIlinkProvider` without
adopting OpenClaw or CowAgent as its application framework. Tencent's upstream
plugin contains enough transport detail to implement QR login, token-authenticated
HTTP calls, long-poll receiving, text normalization, and text sends. The protocol
is nevertheless an evolving implementation-level interface, not a conventional
documented WeChat bot platform with a clearly established developer entitlement
model. The main product risk is proactive delivery: `sendmessage` requires a
per-conversation `context_token`; the official source says it must be echoed, and
the upstream CowAgent channel persists it for scheduled pushes, while a current
upstream issue reports empirical expiry after roughly 48 hours. The recommended
path is therefore a narrow, text-only direct iLink spike behind the existing
provider interface, with OpenClaw/CowAgent retained only as fallback research
options.

## 2. Tencent architecture

The observed architecture is:

```text
phone WeChat account
        ↓ QR scan + confirmation
Tencent iLink bot service
        ↓ HTTPS JSON API
our process / channel adapter
        ↓
IncomingMessage → MessageRouter → OutgoingMessage
```

Tencent's repository is a TypeScript OpenClaw channel plugin, not the Inbox
Agent itself. Its README explicitly requires an installed OpenClaw CLI and
documents plugin installation, QR login, and gateway restart. It also says that
developers integrating their own backend should implement the listed HTTP JSON
interfaces. [Tencent/openclaw-weixin README](https://github.com/Tencent/openclaw-weixin#readme)

### Login lifecycle

The current upstream implementation performs this sequence:

1. POST `https://ilinkai.weixin.qq.com/ilink/bot/get_bot_qrcode?bot_type=3`
   (the current plugin sends a `local_token_list` body). The response contains a
   QR value and a QR image/link value.
2. Display the QR link and have the phone scan and confirm authorization.
3. Poll GET
   `https://ilinkai.weixin.qq.com/ilink/bot/get_qrcode_status?qrcode=...`.
   The implementation handles `wait`, `scaned`, `confirmed`, `expired`,
   `need_verifycode`, `verify_code_blocked`, `scaned_but_redirect`, and
   `binded_redirect`.
4. On `confirmed`, the status response contains `bot_token`, `ilink_bot_id`,
   `baseurl`, and `ilink_user_id`. The source comment identifies
   `ilink_user_id` as the user who scanned the QR code. [Tencent login-qr.ts](https://github.com/Tencent/openclaw-weixin/blob/main/src/auth/login-qr.ts)
5. Use the returned `baseurl` for the account's data-plane requests. The common
   headers include `AuthorizationType: ilink_bot_token`, `Authorization: Bearer
   <bot_token>`, a random `X-WECHAT-UIN`, and iLink app/client-version headers.
   [Tencent api.ts](https://github.com/Tencent/openclaw-weixin/blob/main/src/api/api.ts)

### Identifier meanings

| Identifier | Meaning supported by the sources | Required local handling |
|---|---|---|
| `bot_token` | Bearer credential returned after QR confirmation; used in API authorization. | Treat as a secret. Store locally with restrictive permissions; never log. |
| `ilink_bot_id` / `bot_id` | Stable bot/account identifier returned by login and used by the host's account store. | Use as an account key, not as a user whitelist by itself. |
| `ilink_user_id` | The user ID of the person who scanned the QR code, according to the login source comment. | Store as sensitive account metadata; do not assume it is the conversation peer ID. |
| `from_user_id` / `to_user_id` | Per-message sender/recipient identifiers in `WeixinMessage` and `sendMessage`. | Map the allowed personal conversation to the actual peer ID observed in messages. |
| `context_token` | Per-conversation token returned on an inbound message and required in a reply/send request. | Keep in a provider-owned secure store keyed by peer/account; do not expose it to the router. |
| `get_updates_buf` | Long-poll cursor returned by `getUpdates` and passed to the next call. | Persist atomically so restarts do not replay or lose the cursor unnecessarily. |
| `baseurl` | Account/data-plane host returned after login. | Persist with the token; do not assume the QR host is the permanent data host. |
| `qrcode` | Short-lived login challenge. | Keep in memory only; never persist or log it. |
| `typing_ticket` | Account configuration value used only for typing indicators. | Out of scope for the first text-only spike. |

The official type definitions describe `context_token` as a field that “must be
passed back when replying,” and describe the message IDs, sender IDs, item list,
and message state fields. [Tencent protocol types](https://github.com/Tencent/openclaw-weixin/blob/main/src/api/types.ts)

## 3. Permission and account requirements

The evidence does not justify treating iLink as the same thing as the official
WeChat Official Account, Enterprise WeChat, or Mini Program APIs.

| Question | Finding |
|---|---|
| Tencent developer credentials/API key required? | **Not established by current public sources.** The QR flow in the Tencent repository does not ask the operator for an app secret or API key; it returns a bot token after phone authorization. That is evidence about this flow, not proof that no server-side eligibility checks exist. |
| Approved application required? | **Not established by current public sources.** |
| Enterprise verification required? | **Not established by current public sources.** |
| OpenClaw account/runtime required? | For the Tencent plugin path, **yes**: the README requires the OpenClaw CLI and gateway. For a direct HTTP client, the transport source itself does not technically require the OpenClaw runtime. |
| Secondary WeChat account required? | **No protocol requirement is shown.** The plugin documents multiple QR-created account entries. A dedicated secondary account remains the safer product choice so the bot session is isolated from the primary account. |
| Can a personal WeChat user scan? | The documented flow explicitly says to scan with a phone WeChat account and confirm. The exact rollout/eligibility rules for ordinary accounts are **not established**. |
| Will the normal WeChat client continue normally? | **Not established by current public sources.** Do not promise concurrent use or account safety until a controlled secondary-account test verifies it. |
| Does it appear as a separate conversation/contact? | The API clearly addresses user IDs and private messages, but the exact client UI/contact presentation is **not established by the repository documentation**. |

The Tencent repository is strong evidence that Tencent supplies this particular
plugin and protocol implementation, but it is not evidence of a general,
stable, publicly documented bot entitlement comparable to an Official Account.

## 4. iLink transport/protocol

### Current endpoints and flow

The current Tencent README lists these data-plane operations:

| Operation | Current path | Method/body evidence |
|---|---|---|
| QR fetch | `/ilink/bot/get_bot_qrcode?bot_type=3` | Current plugin implementation sends POST JSON; alternate Python reference uses GET. Treat the Tencent implementation's method as authoritative for a chosen version and test against that version. |
| QR status | `/ilink/bot/get_qrcode_status?qrcode=...` | GET long poll in the current plugin. |
| Receive | `/ilink/bot/getupdates` | POST JSON containing `get_updates_buf`; response returns messages, a new cursor, and a suggested long-poll timeout. |
| Send | `/ilink/bot/sendmessage` | POST JSON with `msg.to_user_id`, `msg.context_token`, and an item list. |
| Account config | `/ilink/bot/getconfig` | POST `ilink_user_id` and optional `context_token`; returns typing configuration. |
| Typing | `/ilink/bot/sendtyping` | POST typing ticket and status. Not needed for the first spike. |
| Upload | `/ilink/bot/getuploadurl` | Media/CDN path. Deliberately out of scope for the first spike. |

The README describes all backend interfaces as HTTP JSON and lists the common
authorization headers. The current source implementation is the stronger
reference for method details because the README's blanket “all POST” wording
does not match its QR-status GET implementation. [Tencent README protocol table](https://github.com/Tencent/openclaw-weixin#backend-api-protocol), [Tencent API implementation](https://github.com/Tencent/openclaw-weixin/blob/main/src/api/api.ts)

### Public API versus implementation detail

- **Documented by the Tencent repository:** plugin prerequisites, QR login
  commands, endpoint names, request/response shapes, authorization header names,
  message fields, and the requirement to echo `context_token`.
- **Official implementation detail:** the fixed QR host, `bot_type=3`, random
  `X-WECHAT-UIN`, iLink app/client-version values, `local_token_list`, redirect
  handling, pair-code states, and exact current HTTP method choices.
- **Inference/operational assumption:** that a direct client will remain
  accepted outside the OpenClaw host, that a token remains usable indefinitely,
  and that a particular personal account will be eligible for the rollout.

## 5. Reactive messaging feasibility

Reactive messaging is feasible in principle. A direct provider can long-poll
`getupdates`, select `message_type=USER`, extract text items, update the peer's
`context_token`, and normalize into this repository's `IncomingMessage`. The
router can then process `/help`, `/update`, or `/action` without changing its
logic. The provider sends the resulting `OutgoingMessage` using the peer ID and
the provider-owned context token.

The first spike should support text only, one explicitly allowed peer, duplicate
message suppression, cursor persistence, and sanitized session errors. Media,
typing, groups, and arbitrary contacts should remain disabled.

## 6. Proactive messaging feasibility

Proactive delivery is **conditionally feasible, not proven as an evergreen
scheduled channel**.

`sendmessage` requires a `context_token`, even when the agent initiates the
send. The official source documents that token as coming from the conversation
message and being passed back in the send body. This means the agent needs a
previous inbound interaction (or a still-valid persisted token) before it can
send an Action Pack.

CowAgent explicitly persists a per-user context-token map in its credentials
file so scheduler-style pushes can survive process restarts without waiting for
the user to ping the bot. Its channel also drops the token on `-14` and treats
the session as needing re-login. [CowAgent context-token persistence](https://github.com/zhayujie/CowAgent/blob/master/channel/weixin/weixin_channel.py), [CowAgent send handling](https://github.com/zhayujie/CowAgent/blob/master/channel/weixin/weixin_channel.py#L2576-L2674)

The current Tencent repository does not publish a token lifetime in the README
or type definitions. A current issue in that upstream repository reports an
empirical pattern of agent-initiated sends failing with `ret=-2` after roughly
48 hours without new inbound activity, then succeeding after the user sends a
new message. That is an upstream observation, not a formal protocol guarantee.
[Tencent issue #225](https://github.com/Tencent/openclaw-weixin/issues/225)

Therefore a scheduler design must:

1. Persist the latest token per peer/account without logging it.
2. Attempt the scheduled send only when a token exists.
3. Treat stale-token responses as a recoverable delivery state, not as a reason
   to repeatedly retry or silently discard the Action Pack.
4. Notify the user through another local channel or wait for a fresh inbound
   interaction before retrying.
5. Keep a manual re-login path for bot-token/session invalidation.

The desired `10:00 → Action Pack → WeChat` experience is thus possible for a
recently active conversation, but an unattended always-on guarantee is not
established.

## 7. Direct-provider feasibility in this repository

### Proposed internal shape

```text
WeixinIlinkProvider
  ├── IlinkAuthClient       QR fetch/status, credential result
  ├── IlinkApiClient        headers, getUpdates, sendMessage
  ├── IlinkCredentialStore  bot token, bot id, base URL, user id
  ├── IlinkConversationStore peer → context token
  └── cursor/dedupe store    get_updates_buf and message IDs
```

The minimum text-only implementation consists of QR authentication, an
atomic/restrictive credential store, a long-poll loop, cursor persistence,
message dedupe, text-item extraction, context-token persistence, `sendmessage`,
stale-session handling, and a strict whitelist. The CowAgent transport file is
approximately 400 lines before the channel lifecycle and media code; a narrow
Python implementation should be roughly 300–600 lines plus focused tests. That
is an estimate based on the reference code, not a protocol promise.

### Fit with the existing seam

The existing interface in `backend/app/personal_agent/providers/base.py` is:

```text
receive() -> list[IncomingMessage]
send(OutgoingMessage) -> None
```

No router, `EmailAgentService`, `ChatAgent`, chat SQLite schema, or core Inbox
Agent dependency needs to change. The provider can:

- map `from_user_id` to `IncomingMessage.sender_id` and
  `conversation_id`;
- update its private context-token store before returning an inbound message;
- resolve the token internally when `send()` receives an `OutgoingMessage`;
- enforce the configured peer whitelist before any network send;
- expose a separate `poll_once()`/runtime loop later without leaking iLink
  objects above the provider.

The existing `PersonalAgentRuntime` is pull-oriented, so the smallest live
spike can call `receive()` in a supervised loop. No provider-neutral interface
change is required for reactive text. Proactive delivery requires provider
internal context lookup; the token should not be added to `OutgoingMessage` or
chat history merely to satisfy transport details.

## 8. CowAgent comparison

CowAgent is a useful Python reference, not a dependency to import into this
application. Its `weixin_api.py` directly calls the iLink HTTP endpoints using
`requests`, constructs the auth headers, performs QR login/status polling,
long-polls updates, and sends text with `context_token`. Its channel normalizes
messages, persists per-user context tokens, writes credentials atomically, and
re-logs in after the `-14` stale-session error. [CowAgent Weixin API](https://github.com/zhayujie/CowAgent/blob/master/channel/weixin/weixin_api.py), [CowAgent Weixin channel](https://github.com/zhayujie/CowAgent/blob/master/channel/weixin/weixin_channel.py)

Reuse conceptually:

- endpoint/header construction;
- QR status state machine;
- cursor and dedupe handling;
- context-token persistence and invalidation;
- atomic credentials writes;
- text chunking and sanitized error categories.

Do not import:

- CowAgent's global channel singleton;
- its agent/bridge/context framework;
- media download/upload and AES handling;
- its broad file cache, voice, scheduler, or tool behavior;
- its account/config conventions.

The direct provider should remain a small adapter to this repository's typed
provider boundary.

## 9. External-framework fallback

If direct iLink calls fail because this account is not eligible, the protocol is
withdrawn, or token/session behavior cannot be made reliable, the smallest
fallback is a separate OpenClaw process with `@tencent-weixin/openclaw-weixin`
installed and a local adapter around its inbound/outbound boundary:

```text
Inbox Agent / personal_agent
        ↓ localhost IPC or HTTP adapter
OpenClaw gateway + Tencent plugin
        ↓ iLink
WeChat
```

Do not move classification, SQLite, or the router into OpenClaw. This fallback
adds process supervision and a second message/authorization boundary, but lets
the mature plugin own QR login, account persistence, re-login, and protocol
churn. It also inherits OpenClaw version coupling: the current README says the
plugin checks host versions and requires a matching OpenClaw release.

## 10. Retired desktop experiment

The former Windows desktop UI-automation route was retired after the direct
iLink provider was live verified. It is retained only as historical context in
this audit; there is no desktop provider, dependency, configuration, or setup
path in the current application. The stable baseline is the direct text-only
iLink transport.

## 11. Security and credential model

Recommended local state, outside source control:

| State | Purpose | Sensitivity/lifetime |
|---|---|---|
| `bot_token` | Bearer authorization for all data-plane calls. | Highest sensitivity; persists across restarts until invalidated. |
| `bot_id` / `ilink_bot_id` | Account identity and file/config key. | Sensitive identifier; durable. |
| `ilink_user_id` | QR-scanning owner/control identity. | Sensitive identifier; durable. |
| returned `baseurl` | Route data-plane calls for this account. | Configuration state; persist with credentials. |
| peer `context_token` | Authorizes the conversation send context. | Secret-like, per peer, expires/invalidates; persist atomically but redact everywhere. |
| `get_updates_buf` | Resume cursor for long polling. | Integrity-sensitive; persist atomically. |
| message IDs/dedupe window | Prevent duplicate processing. | Operational metadata; bounded retention is sufficient. |
| QR value/link and pair code | Temporary login challenge. | Very short-lived; memory only, never logs. |
| typing ticket | Typing indicator authorization. | Optional and short-lived for our scope; do not implement initially. |

Use a dedicated local directory such as `data/personal_wechat/`, an atomic temp
file + replace write, restrictive permissions where available, and a gitignore
rule. Do not put tokens in the existing `chat_messages` table or `IncomingMessage`;
those are application history, not transport secrets. Logs may include provider,
endpoint category, HTTP status, and sanitized error codes, but never bearer
tokens, QR links, context tokens, or raw message content.

## 12. Decision matrix

| Option | Setup | Official/platform status | Reactive | Proactive | Stability/maintenance | Fit |
|---|---|---|---|---|---|---|
| Direct Tencent/iLink provider | Medium; QR flow + local state required | Tencent-owned implementation, but public entitlement/GA status is not established | Strong in protocol | Conditional on fresh context token; expiry risk | Own protocol maintenance; small surface | Best architectural fit |
| CowAgent channel extraction | Medium-high; extract Python code and adapt | Reference implementation, not protocol authority | Strong | Channel supports sends and persists context tokens | Must track CowAgent and iLink changes | Good learning source, poor dependency boundary |
| OpenClaw service/plugin adapter | High operationally; Node/OpenClaw + plugin + IPC | Tencent plugin path, host-version coupled | Strong if gateway works | Same iLink context-token constraints, but mature re-login | Outsources protocol churn; adds process boundary | Best fallback if direct spike is blocked |
| Retired desktop UI experiment | Windows/client-specific setup | Non-official UI automation | Historically worked in narrow cases | Fragile and not part of the baseline | High maintenance risk | Retired; no active code |

## 13. Recommended spike

The next implementation spike should be intentionally narrow:

1. Add an opt-in `WeixinIlinkProvider` behind `PersonalMessagingProvider`.
2. Implement QR fetch/status using the current Tencent request shapes, without
   adding OpenClaw or CowAgent as dependencies.
3. Persist only `bot_token`, `bot_id`, `ilink_user_id`, returned `baseurl`, and
   cursor state in a local permission-restricted file.
4. Long-poll one account and one explicitly whitelisted peer.
5. Normalize only text `USER` messages into `IncomingMessage`.
6. Cache the latest peer `context_token` privately in the provider.
7. Route `/help` through the existing `MessageRouter` and send one text reply.
8. Add fake-HTTP tests for QR confirmation, cursor continuation, normalization,
   stale-token errors, and whitelist rejection.
9. Do one manual secondary-account test only after the user explicitly confirms
   the account and is prepared for QR/session risk.
10. Defer proactive scheduling until a measured token-refresh strategy exists.

The spike should not include RAG, general LLM chat, media, groups, scheduler
integration, multi-user support, production deployment, or OpenClaw adoption.

## 14. Evidence table

| Claim | Source | Source type | Confidence |
|---|---|---|---|
| Tencent publishes an OpenClaw WeChat channel plugin with QR login and requires OpenClaw CLI for that plugin path. | [Tencent README](https://github.com/Tencent/openclaw-weixin#readme) | Official Tencent repository | Confirmed |
| QR confirmation returns `bot_token`, `ilink_bot_id`, `baseurl`, and scanner `ilink_user_id`. | [Tencent login-qr.ts](https://github.com/Tencent/openclaw-weixin/blob/main/src/auth/login-qr.ts) | Official Tencent implementation | Confirmed |
| The current data-plane paths are getupdates, sendmessage, getconfig, sendtyping, and getuploadurl. | [Tencent README/API](https://github.com/Tencent/openclaw-weixin/blob/main/src/api/api.ts) | Official Tencent repository | Confirmed |
| `context_token` is returned on messages and must be passed back to sendMessage. | [Tencent protocol types/README](https://github.com/Tencent/openclaw-weixin/blob/main/src/api/types.ts) | Official Tencent repository | Confirmed |
| A direct backend can implement the listed HTTP interfaces without importing the OpenClaw application framework. | Tencent README says developers integrating their own backend should implement the interfaces; transport code is in the plugin repository. | Official Tencent repository, interpreted | High confidence, but long-term access is not guaranteed |
| CowAgent directly implements the iLink HTTP client, QR flow, long poll, and send. | [CowAgent weixin_api.py](https://github.com/zhayujie/CowAgent/blob/master/channel/weixin/weixin_api.py) | Upstream framework | Confirmed |
| CowAgent persists context tokens for scheduler-style pushes and invalidates stale tokens. | [CowAgent weixin_channel.py](https://github.com/zhayujie/CowAgent/blob/master/channel/weixin/weixin_channel.py) | Upstream framework | Confirmed |
| Context tokens may expire after roughly 48 hours without inbound activity. | [Tencent issue #225](https://github.com/Tencent/openclaw-weixin/issues/225) | Upstream issue / empirical report | Possible/likely, not a formal specification |
| No developer key, enterprise verification, or approved application is required. | No such requirement appears in the inspected flow. | Absence-of-evidence inference | Not established |
| The normal WeChat client continues normally and the bot appears as a specific separate UI conversation. | No explicit statement in inspected primary sources. | Absence of evidence | Not established |
| The current plugin has material version coupling and active protocol churn. | README compatibility table and [CHANGELOG](https://github.com/Tencent/openclaw-weixin/blob/main/CHANGELOG.md). | Official Tencent repository | Confirmed |
| This repository's router/service need no iLink-specific changes. | `backend/app/personal_agent/providers/base.py`, `router.py`, `service.py`, and `service_runner.py`. | Local repository source | Confirmed for the proposed text-only provider |

## Final recommendation

Next task:

- implement the text-only provider behind the existing protocol;
- add a provider-owned credential/context-token store;
- use fake HTTP responses for all automated tests;
- require explicit opt-in and one allowed peer;
- begin with QR login and `/help` only;
- persist and resume `get_updates_buf` safely;
- treat stale-token sends as visible delivery failures;
- do not add scheduler/proactive delivery until token lifetime is measured;
- keep OpenClaw/CowAgent as an adapter fallback, not a core dependency.

RECOMMENDATION: BUILD DIRECT ILINK PROVIDER
