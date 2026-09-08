/**
 * Assistant workspace with visible durable state. API mode dispatches commands
 * or GPT questions; mock mode offers local commands and literal fixture search.
 */
import { useMemo, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import type { ActionView } from '../domain/actionView'
import type { AssistantQueryRequest, AssistantQueryResult } from '../domain/assistantQuery'
import { STATUS_LABELS } from '../lib/status'
import { formatDeadline, formatTimestamp, formatWaitingSince, relativeDay } from '../lib/format'
import './assistant.css'

export type { AssistantQueryResult }

/** True when deadline is today or later and within the next 7 days. */
function dueWithinSevenDays(action: ActionView): boolean {
  if (!action.deadline) return false
  const today = new Date(new Date().toISOString().slice(0, 10) + 'T00:00:00Z')
  const end = new Date(today)
  end.setUTCDate(end.getUTCDate() + 7)
  const due = new Date(action.deadline + 'T00:00:00Z')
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
 * Offline fixture commands and literal search. This does not interpret natural
 * language. The UI labels this mode explicitly; no API/model is called.
 */
export function answerQuery(actions: ActionView[], query: string): AssistantQueryResult {
  const q = query.trim()
  const command = q.split(/\s+/, 1)[0].toLowerCase()
  const argument = q.slice(command.length).trim()
  const active = actions.filter(
    (a) => a.status === 'needs_user_action' || a.status === 'waiting_for_other_party',
  )
  if (q.startsWith('/') && ((command !== '/search' && argument) ||
      !['/today', '/waiting', '/due', '/completed', '/search'].includes(command) ||
      (command === '/search' && !argument))) {
    return { matches: [], kind: 'no-match', mode: 'mock', summary:
      'Supported commands: /today, /waiting, /due, /completed, /search <query>.' }
  }
  if (command === '/today') {
    const matches = active.filter((a) => a.status === 'needs_user_action')
    return {
      matches,
      kind: 'needs-today',
      summary: `Based on ${actions.length} tracked Actions, ${matches.length} currently need your action.`,
    }
  }
  if (command === '/waiting') {
    const matches = active.filter((a) => a.status === 'waiting_for_other_party')
    return {
      matches,
      kind: 'waiting',
      summary: `Based on ${actions.length} tracked Actions, you are waiting on ${matches.length}.`,
    }
  }
  if (command === '/due') {
    const matches = active.filter(dueWithinSevenDays).sort(byDeadline)
    return {
      matches,
      kind: 'due-soon',
      summary: `Based on ${actions.length} tracked Actions, ${matches.length} are due within 7 days.`,
    }
  }
  if (command === '/completed') {
    const matches = actions.filter((a) => a.status === 'completed')
    return { matches, kind: 'free-text', summary: `${matches.length} completed fixture Actions.` }
  }
  if (q) {
    const matches = actions.filter((a) => freeTextMatch(a, command === '/search' ? argument : q))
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

const SUGGESTED_QUERIES = [
  {
    label: 'What needs me today?',
    request: { query: '/today' } satisfies AssistantQueryRequest,
  },
  {
    label: 'What am I waiting on?',
    request: { query: '/waiting' } satisfies AssistantQueryRequest,
  },
  {
    label: "What's due soon?",
    request: { query: '/due' } satisfies AssistantQueryRequest,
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
    () => actions.find((a) => a.id === selectedId) ??
      messages.flatMap((m) => m.result?.matches ?? []).find((a) => a.id === selectedId) ?? null,
    [actions, selectedId, messages],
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
      const result = { ...answerQuery(actions, request?.query ?? trimmed), mode: 'mock' as const }
      setMessages((prev) => [...prev, { id: nextId.current++, role: 'system', result }])
      return
    }
    setQuerying(true)
    const priorQuestions = messages.filter((m) => m.role === 'user' && m.text).slice(-6).map((m) => m.text!)
    const retrievalRequest = request ?? ({ query: trimmed,
      ...(priorQuestions.length ? { previous_queries: priorQuestions } : {}),
    } satisfies AssistantQueryRequest)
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
              <span className="assistant-role">{message.role === 'user' ? 'You' : message.id === 0 ? 'System' : 'Assistant'}</span>
              {message.text ? <p className="assistant-text">{message.text}</p> : null}
              {message.id === 0 ? <p className="assistant-text">
                {queryAssistant ? 'Questions use OpenAI with retrieved evidence. Slash commands run locally.' :
                  'Mock demo: use the chips, slash commands, or literal search. No model is connected.'}
              </p> : null}
              {message.result ? (
                <div className="assistant-answer">
                  {message.result.mode ? <small>{message.result.mode === 'mock' ? 'Mock data · local search' :
                    message.result.mode === 'command' ? 'Command · no model call' : 'Assistant · retrieved evidence'}</small> : null}
                  <p className="assistant-summary" style={{ whiteSpace: 'pre-wrap' }}>{message.result.summary}</p>
                  {message.result.error ? <p role="status">{message.result.error.message}</p> : null}
                  {(message.result.provenance?.length ?? 0) > 0 ? (
                    <details className="assistant-sources">
                      <summary>Sources ({message.result.provenance!.length})</summary>
                      <p>Retrieved context; excerpts may be incomplete.</p>
                      {message.result.provenance!.map((source) => (
                        <blockquote className="assistant-quote" key={source.sourceType + ':' + source.sourceId}>
                          <cite>{source.label ?? source.sourceType}{source.direction ? ` · ${source.direction}` : ''}
                            {source.timestamp ? ` · ${formatTimestamp(source.timestamp)}` : ''}</cite>
                          {source.excerpt ? <p>{source.excerpt}</p> : null}
                          <small>{source.sourceType}: {source.sourceId}
                            {source.actionId ? ` · Action: ${source.actionId}` : ''}
                            {source.conversationId ? ` · Conversation: ${source.conversationId}` : ''}</small>
                        </blockquote>
                      ))}
                    </details>
                  ) : null}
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
            maxLength={2000}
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
