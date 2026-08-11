# Conversation hydration contract

H3A adds an optional provider capability for fetching provider-side history.
It is not wired into normal ingestion, classification, persistence, or digest
generation.

```text
application orchestration
      |
      v
ConversationHydrationProvider.fetch_conversation(account, provider_hint)
      |
      +-- GmailConversationHydrationProvider
      |       users.threads().get(...)
      |
      +-- future Outlook / QQ / other provider implementations
      |
      v
list[NormalizedEmail]
```

## Contract and capability

`connectors.hydration.ConversationHydrationProvider` is a small optional
protocol. It accepts an account identity plus an opaque provider conversation
identifier and returns `NormalizedEmail` values. It contains no Gmail API
terms. `require_conversation_hydration` raises
`ConversationHydrationUnsupportedError` for providers that do not implement
the capability; application code does not branch on provider names.

## Gmail implementation

`connectors.gmail_connector.GmailConversationHydrationProvider` uses the
existing Gmail OAuth/service construction and performs exactly one:

```text
users().threads().get(userId="me", id=<provider hint>, format="full")
```

Each returned message is normalized through the existing
`gmail_parser.convert_gmail_message_to_email` function. The result preserves
direction, RFC reply headers, account identity, message identity, and the
opaque provider conversation hint. Results are sorted by normalized timestamp
and message ID.

The configured account must match the account supplied to the request. This
prevents a thread ID from being evaluated against the wrong mailbox context.
The provider does not write SQLite, create memberships, classify, or generate a
digest. Existing SQLite identity/upsert logic can deduplicate hydrated messages
later because provider, account, and message ID are preserved.

Malformed messages are logged with sanitized provider/message metadata and
skipped when valid siblings exist. An empty response or a response with no
usable messages raises `GmailConversationHydrationError`; provider/API errors
are wrapped with exception chaining.

## Runtime boundary

`ConversationHydrationService` is the H3B orchestration boundary. It decides
when a tracked conversation is relevant enough to hydrate and persists returned
evidence without classifying hydrated siblings. The Gmail query, classifier,
digest, `EmailAgentService`, and Personal Agent do not call provider APIs
directly.

The provider result remains list-compatible and may expose `complete` and
`skipped_message_count` when malformed sibling messages were skipped.
