/**
 * UI Concept C — "Assistant + Visible State".
 *
 * Mental model: a deterministic Assistant workspace that can search and
 * summarize the user's tracked Actions. There is no LLM persona or invented
 * answer: mock mode uses the pure `answerQuery` fallback, while API mode calls
 * the explicit read-only retrieval seam. The side panel makes the agent's
 * state visible at all times; clicking any item opens shared detail.
 */
import { useMemo, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import type { ActionView } from '../domain/actionView'
import type { AssistantQueryRequest, AssistantQueryResult } from '../domain/assistantQuery'
import { STATUS_LABELS } from '../lib/status'
import { formatDeadline, formatTimestamp, formatWaitingSince, relativeDay } from '../lib/format'
import './assistant.css'

export type { AssistantQueryResult }

const NEEDS_PATTERNS = [
  'what needs me today',
  'what needs me',
  'needs me today',
  'needs me',
  'need my action',
  'needs my attention',
  'needs my action today',
]
const WAITING_PATTERNS = ['what am i waiting on', 'waiting on', 'am i waiting']
const DUE_SOON_PATTERNS = ["what's due soon", 'whats due soon', 'due soon', "what's due", 'due']

const NORMALIZE_ALLOWED = "abcdefghijklmnopqrstuvwxyz0123456789 '"

function normalize(text: string): string {
  // Regex-free on purpose: keeps this pure/deterministic across repeated calls
  // (no shared RegExp object state).
  const lowered = text.toLowerCase()
  let spaced = ''
  for (const ch of lowered) {
    spaced += NORMALIZE_ALLOWED.includes(ch) ? ch : ' '
  }
  return spaced.split(' ').filter(Boolean).join(' ')
}

/** True when deadline is today or later and within the next 7 days. */
function dueWithinSevenDays(action: ActionView): boolean {
  if (!action.deadline) return false
  const today = new Date()
  today.setHours(0, 0, 0, 0)
  const end = new Date(today)
  end.setDate(end.getDate() + 7)
  const due = new Date(action.deadline + 'T00:00:00')
  return due >= today && due <= end
}

function freeTextMatch(action: ActionView, query: string): boolean {
  const haystacks: string[] = [action.goal]
  for (const e of action.evidence) {
    haystacks.push(e.party, e.subject, e.excerpt)
  }
  const needle = query.toLowerCase()
  return haystacks.some((h) => h.toLowerCase().includes(needle))
}

/**
 * Deterministic local query answering. Pure: same inputs -> same output,
 * no network, no model. Grammar:
 *   needs-today : "what needs me (today)?" / "needs my attention"
 *   waiting     : "what am I waiting on?" / "waiting on"
 *   due-soon    : "what's due soon?" / "due" -> deadline within 7 days
 *   free-text   : substring across goal + party + subject + excerpt
 *   no-match    : anything else -> empty matches
 */
export function answerQuery(actions: ActionView[], query: string): AssistantQueryResult {
  const q = normalize(query)
  const active = actions.filter(
    (a) => a.status === 'needs_user_action' || a.status === 'waiting_for_other_party',
  )
  if (q && NEEDS_PATTERNS.some((p) => q.includes(p))) {
    const matches = active.filter((a) => a.status === 'needs_user_action')
    return {
      matches,
      kind: 'needs-today',
      summary: `Based on ${actions.length} tracked Actions, ${matches.length} currently need your action.`,
    }
  }
  if (q && WAITING_PATTERNS.some((p) => q.includes(p))) {
    const matches = active.filter((a) => a.status === 'waiting_for_other_party')
    return {
      matches,
      kind: 'waiting',
      summary: `Based on ${actions.length} tracked Actions, you are waiting on ${matches.length}.`,
    }
  }
  if (q && DUE_SOON_PATTERNS.some((p) => q.includes(p))) {
    const matches = active.filter(dueWithinSevenDays).sort(byDeadline)
    return {
      matches,
      kind: 'due-soon',
      summary: `Based on ${actions.length} tracked Actions, ${matches.length} are due within 7 days.`,
    }
  }
  if (q) {
    const matches = active.filter((a) => freeTextMatch(a, q))
    return {
      matches,
      kind: matches.length > 0 ? 'free-text' : 'no-match',
      summary:
        matches.length > 0
          ? `Based on ${actions.length} tracked Actions, found ${matches.length} matching your search.`
          : 'No matching Actions found.',
    }
  }
  return { matches: [], kind: 'no-match', summary: 'No matching Actions found.' }
}

function byDeadline(a: ActionView, b: ActionView): number {
  const da = a.deadline ? new Date(a.deadline).getTime() : Infinity
  const db = b.deadline ? new Date(b.deadline).getTime() : Infinity
  return da - db
}

interface Message {
  id: number
  role: 'system' | 'user'
  text?: string
  result?: AssistantQueryResult
}

const INTRO_TEXT =
  'I can search and summarize your tracked Actions. Answers use the same Action state and recorded evidence shown in this workspace.'

function localDateOffset(days: number): string {
  const value = new Date()
  value.setDate(value.getDate() + days)
  const year = value.getFullYear()
  const month = String(value.getMonth() + 1).padStart(2, '0')
  const day = String(value.getDate()).padStart(2, '0')
  return `${year}-${month}-${day}`
}

const SUGGESTED_QUERIES = [
  {
    label: 'What needs me today?',
    request: { operation: 'list_actions', state: 'needs_user_action' } satisfies AssistantQueryRequest,
  },
  {
    label: 'What am I waiting on?',
    request: { operation: 'list_actions', state: 'waiting_for_other_party' } satisfies AssistantQueryRequest,
  },
  {
    label: "What's due soon?",
    request: {
      operation: 'list_actions',
      due_after: localDateOffset(0),
      due_before: localDateOffset(7),
    } satisfies AssistantQueryRequest,
  },
]

interface Props {
  actions: ActionView[]
  onComplete: (id: string) => void
  onCancel: (id: string) => void
  onSelect: (id: string) => void
  selectedId?: string | null
  loading: boolean
  error: string | null
  onRetry: () => void
  queryAssistant?: (request: AssistantQueryRequest) => Promise<AssistantQueryResult>
}

export function AssistantView({
  actions,
  onComplete,
  onCancel,
  onSelect,
  selectedId,
  loading,
  error,
  onRetry,
  queryAssistant,
}: Props) {
  const [messages, setMessages] = useState<Message[]>([{ id: 0, role: 'system', text: INTRO_TEXT }])
  const [draft, setDraft] = useState('')
  const [querying, setQuerying] = useState(false)
  const [queryError, setQueryError] = useState<string | null>(null)
  const nextId = useRef(1)

  const needsYou = useMemo(() => actions.filter((a) => a.status === 'needs_user_action'), [actions])
  const waiting = useMemo(
    () => actions.filter((a) => a.status === 'waiting_for_other_party'),
    [actions],
  )
  const upcoming = useMemo(
    () =>
      actions
        .filter(
          (a) =>
            (a.status === 'needs_user_action' || a.status === 'waiting_for_other_party') &&
            a.deadline !== undefined,
        )
        .sort(byDeadline)
        .slice(0, 3),
    [actions],
  )
  const selected = useMemo(
    () => actions.find((a) => a.id === selectedId) ?? null,
    [actions, selectedId],
  )

  function ask(query: string, request?: AssistantQueryRequest) {
    const trimmed = query.trim()
    if (!trimmed || loading || querying) return
    setMessages((prev) => [
      ...prev,
      { id: nextId.current++, role: 'user', text: trimmed },
    ])
    setDraft('')
    setQueryError(null)
    if (queryAssistant === undefined) {
      const result = answerQuery(actions, trimmed)
      setMessages((prev) => [...prev, { id: nextId.current++, role: 'system', result }])
      return
    }
    setQuerying(true)
    const retrievalRequest = request ?? ({ operation: 'search_evidence', query: trimmed } satisfies AssistantQueryRequest)
    void queryAssistant(retrievalRequest)
      .then((result) => {
        setMessages((prev) => [...prev, { id: nextId.current++, role: 'system', result }])
      })
      .catch((err) => {
        const detail = err instanceof Error ? err.message : String(err)
        setQueryError(detail)
        setMessages((prev) => [
          ...prev,
          { id: nextId.current++, role: 'system', text: `Assistant query failed: ${detail}` },
        ])
      })
      .finally(() => setQuerying(false))
  }

  function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    ask(draft)
  }

  function renderActionCard(action: ActionView) {
    return (
      <button
        key={action.id}
        type="button"
        className={'assistant-card assistant-status-' + action.status}
        onClick={() => onSelect(action.id)}
      >
        <span className="assistant-card-status">{STATUS_LABELS[action.status]}</span>
        <span className="assistant-card-goal">{action.goal}</span>
        {action.deadline ? (
          <span className="assistant-card-deadline">Due {formatDeadline(action.deadline)}</span>
        ) : null}
        {action.waitingSince ? (
          <span className="assistant-card-waiting">
            Waiting {formatWaitingSince(action.waitingSince)}
          </span>
        ) : null}
      </button>
    )
  }

  return (
    <div className="assistant-layout">
      <main className="assistant-main" aria-label="Assistant transcript">
        <ol className="assistant-transcript">
          {messages.map((message) => (
            <li key={message.id} className={'assistant-message assistant-' + message.role}>
              <span className="assistant-role">{message.role === 'user' ? 'You' : 'System'}</span>
              {message.text ? <p className="assistant-text">{message.text}</p> : null}
              {message.result ? (
                <div className="assistant-answer">
                  <p className="assistant-summary">{message.result.summary}</p>
                  {message.result.matches.length > 0 ? (
                    <div className="assistant-cards">
                      {message.result.matches.map(renderActionCard)}
                    </div>
                  ) : null}
                </div>
              ) : null}
            </li>
          ))}
          {loading ? (
            <li className="assistant-loading">Loading tracked Actions…</li>
          ) : null}
          {querying ? <li className="assistant-loading">Searching tracked evidence...</li> : null}
        </ol>

        {error ? (
          <div className="assistant-error" role="alert">
            <p>{error}</p>
            <button type="button" className="assistant-retry" onClick={onRetry}>
              Retry
            </button>
          </div>
        ) : null}

        {queryError ? <div className="assistant-error" role="alert">{queryError}</div> : null}

        {!loading && !error && actions.length === 0 ? (
          <p className="assistant-empty">No tracked Actions yet. Nothing to search.</p>
        ) : null}

        {selected ? (
          <section className="assistant-detail" aria-label="Selected Action detail">
            <h2 className="assistant-detail-goal">{selected.goal}</h2>
            <p className="assistant-detail-meta">
              <span className={'assistant-chip assistant-status-' + selected.status}>
                {STATUS_LABELS[selected.status]}
              </span>
              {selected.deadline ? (
                <span> Deadline: {selected.deadline} ({formatDeadline(selected.deadline)})</span>
              ) : null}
            </p>

            <div className="assistant-interpretation">
              <h3>System</h3>
              {selected.rationale ? <p>{selected.rationale}</p> : null}
              <p>
                <strong>Resolved when:</strong> {selected.resolutionCondition}
              </p>
            </div>

            <div className="assistant-sources">
              <h3>Sources</h3>
              {selected.evidence.length === 0 ? (
                <p>No recorded evidence for this Action.</p>
              ) : (
                selected.evidence.map((e) => (
                  <blockquote key={e.id} className="assistant-quote">
                    <cite>
                      {e.direction === 'inbound' ? 'From' : 'To'} {e.party} ·{' '}
                      {formatTimestamp(e.timestamp)}
                    </cite>
                    <p className="assistant-quote-subject">{e.subject}</p>
                    <p className="assistant-quote-excerpt">“{e.excerpt}”</p>
                  </blockquote>
                ))
              )}
            </div>

            <div className="assistant-actions-row">
              <button type="button" onClick={() => onComplete(selected.id)}>
                Complete
              </button>
              <button type="button" onClick={() => onCancel(selected.id)}>
                Cancel
              </button>
            </div>

            {selected.lifecycleHistory && selected.lifecycleHistory.length > 0 ? (
              <div className="assistant-history">
                <h3>Lifecycle history</h3>
                <ul>
                  {selected.lifecycleHistory.map((entry, index) => (
                    <li key={index}>
                      {entry.eventType} · {relativeDay(entry.occurredAt)} · {entry.origin} ·{' '}
                      {entry.evidenceCount} evidence
                      {entry.reason ? ` — ${entry.reason}` : ''}
                    </li>
                  ))}
                </ul>
              </div>
            ) : null}
          </section>
        ) : null}

        <form className="assistant-composer" onSubmit={handleSubmit}>
          <div className="assistant-chips" role="list">
            {SUGGESTED_QUERIES.map(({ label, request }) => (
              <button
                key={label}
                type="button"
                role="listitem"
                className="assistant-chip-button"
                disabled={loading || querying}
                onClick={() => ask(label, request)}
              >
                {label}
              </button>
            ))}
          </div>
          <input
            type="text"
            className="assistant-input"
            aria-label="Search your tracked Actions"
            placeholder="Search your tracked Actions…"
            value={draft}
            disabled={loading || querying}
            onChange={(event) => setDraft(event.target.value)}
          />
          <button type="submit" className="assistant-send" disabled={loading || querying || !draft.trim()}>
            Ask
          </button>
        </form>
      </main>

      <aside className="assistant-panel" aria-label="Visible state panel">
        <section className="assistant-panel-section">
          <h3>
            {STATUS_LABELS.needs_user_action} ({needsYou.length})
          </h3>
          {needsYou.length === 0 ? (
            <p className="assistant-panel-empty">Nothing needs you right now.</p>
          ) : (
            needsYou.map(renderPanelItem)
          )}
        </section>
        <section className="assistant-panel-section">
          <h3>
            {STATUS_LABELS.waiting_for_other_party} ({waiting.length})
          </h3>
          {waiting.length === 0 ? (
            <p className="assistant-panel-empty">Not waiting on anyone.</p>
          ) : (
            waiting.map(renderPanelItem)
          )}
        </section>
        <section className="assistant-panel-section">
          <h3>Upcoming deadlines</h3>
          {upcoming.length === 0 ? (
            <p className="assistant-panel-empty">No upcoming deadlines.</p>
          ) : (
            upcoming.map(renderPanelItem)
          )}
        </section>
      </aside>
    </div>
  )

  function renderPanelItem(action: ActionView) {
    return (
      <button
        key={action.id}
        type="button"
        className={
          'assistant-panel-item' +
          (action.recommended ? ' assistant-panel-item-recommended' : '') +
          (action.id === selectedId ? ' assistant-panel-item-selected' : '')
        }
        onClick={() => onSelect(action.id)}
      >
        <span className="assistant-panel-item-goal">{action.goal}</span>
        <span className="assistant-panel-item-meta">
          {action.deadline
            ? `Due ${formatDeadline(action.deadline)}`
            : action.waitingSince
              ? `Waiting ${formatWaitingSince(action.waitingSince)}`
              : STATUS_LABELS[action.status]}
        </span>
        {action.recommended && action.recommendationReason ? (
          <span className="assistant-panel-item-rec">{action.recommendationReason}</span>
        ) : null}
      </button>
    )
  }
}
