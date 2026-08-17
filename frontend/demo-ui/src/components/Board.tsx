import { useState } from 'react'
import type { ActionView } from '../domain/actionView'
import type { ActionStatus } from '../domain/actionView'
import { boardSections } from '../domain/categories'
import { ActionRow } from './ActionRow'

interface Props {
  actions: ActionView[]
  onOpenAction: (id: string) => void
  onComplete: (id: string) => void
  onStatusChange: (id: string, status: ActionStatus) => void
  onRefresh: () => void
  refreshing: boolean
  persistedStatuses?: ActionStatus[]
  canUncomplete?: boolean
  sourceLabel?: string
}

type Tone = 'recommended' | 'needsYou' | 'waiting' | 'closed'

interface SectionProps {
  title: string
  tone: Tone
  count: number
  actions: ActionView[]
  onOpenAction: (id: string) => void
  onComplete: (id: string) => void
  onStatusChange: (id: string, status: ActionStatus) => void
  persistedStatuses?: ActionStatus[]
  canUncomplete?: boolean
}

function Section({ title, tone, count, actions, onOpenAction, onComplete, onStatusChange, persistedStatuses, canUncomplete }: SectionProps) {
  return (
    <section className={'board-section section-' + tone} aria-label={title}>
      <h2 className="section-title">
        {title}
        <span className="section-count">{count}</span>
      </h2>
      <ul className="action-list">
        {actions.length === 0 ? (
          <li className="list-empty">Nothing here right now.</li>
        ) : (
          actions.map((action) => (
            <ActionRow
              key={action.id}
              action={action}
              onOpen={() => onOpenAction(action.id)}
              onComplete={() => onComplete(action.id)}
              onStatusChange={(status) => onStatusChange(action.id, status)}
              persistedStatuses={persistedStatuses}
              canUncomplete={canUncomplete}
            />
          ))
        )}
      </ul>
    </section>
  )
}

export function Board({ actions, onOpenAction, onComplete, onStatusChange, onRefresh, refreshing, persistedStatuses, canUncomplete, sourceLabel }: Props) {
  const [showCompleted, setShowCompleted] = useState(false)
  const sections = boardSections(actions)

  return (
    <div className="board">
      <header className="board-header">
        <h1>Personal Action Agent</h1>
        <div className="board-tools">
          {sourceLabel !== undefined && <span className="source-badge">{sourceLabel}</span>}
          <button type="button" className="refresh-button" onClick={onRefresh} disabled={refreshing}>
            {refreshing ? 'Refreshing…' : 'Refresh'}
          </button>
        </div>
      </header>

      {sections.recommended.length > 0 && (
        <Section
          title="Recommended"
          tone="recommended"
          count={sections.recommended.length}
          actions={sections.recommended}
          onOpenAction={onOpenAction}
          onComplete={onComplete}
          onStatusChange={onStatusChange}
          persistedStatuses={persistedStatuses}
          canUncomplete={canUncomplete}
        />
      )}

      <Section
        title="Needs You"
        tone="needsYou"
        count={sections.needsYou.length}
        actions={sections.needsYou}
        onOpenAction={onOpenAction}
        onComplete={onComplete}
        onStatusChange={onStatusChange}
        persistedStatuses={persistedStatuses}
        canUncomplete={canUncomplete}
      />

      <Section
        title="Waiting"
        tone="waiting"
        count={sections.waiting.length}
        actions={sections.waiting}
        onOpenAction={onOpenAction}
        onComplete={onComplete}
        onStatusChange={onStatusChange}
        persistedStatuses={persistedStatuses}
        canUncomplete={canUncomplete}
      />

      {sections.closed.length > 0 && (
        <section className="board-section section-closed board-section-closed" aria-label="Completed">
          <button
            type="button"
            className="section-title section-toggle"
            aria-expanded={showCompleted}
            onClick={() => setShowCompleted((value) => !value)}
          >
            <span>Completed</span>
            <span className="section-count">{sections.closed.length}</span>
            <span className="section-chevron" aria-hidden="true">{showCompleted ? '⌃' : '⌄'}</span>
          </button>
          {showCompleted && (
            <ul className="action-list">
              {sections.closed.map((action) => (
                <ActionRow
                  key={action.id}
                  action={action}
                  onOpen={() => onOpenAction(action.id)}
                  onComplete={() => onComplete(action.id)}
                  onStatusChange={(status) => onStatusChange(action.id, status)}
                  persistedStatuses={persistedStatuses}
                  canUncomplete={canUncomplete}
                />
              ))}
            </ul>
          )}
        </section>
      )}
    </div>
  )
}
