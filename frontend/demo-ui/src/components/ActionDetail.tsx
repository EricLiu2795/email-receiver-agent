import { useState } from 'react'
import type { ActionView } from '../domain/actionView'
import type { ActionStatus } from '../domain/actionView'
import { buildTimeline, primarySourceOf } from '../lib/timeline'
import { formatDeadline, formatTimestamp, formatWaitingSince, relativeDay } from '../lib/format'
import { StatusControl } from './StatusControl'
import { isUrgent } from '../domain/categories'
import { DisclosureSection } from './DisclosureSection'
import { EvidenceTimeline } from './EvidenceTimeline'

interface Props {
  action: ActionView
  backLabel: string
  correctedLocally: boolean
  onBack: () => void
  onStatusChange: (status: ActionStatus) => void
  persistedStatuses?: ActionStatus[]
}

/**
 * Level 3 — ACTION DETAIL. Progressive disclosure, information priority:
 * deadline/risk -> title -> status -> what needs to happen -> why it exists
 * -> source -> history -> raw evidence. History and raw evidence stay
 * collapsed by default.
 */
export function ActionDetail({
  action,
  backLabel,
  correctedLocally,
  onBack,
  onStatusChange,
  persistedStatuses,
}: Props) {
  const [showEmail, setShowEmail] = useState(false)
  const source = primarySourceOf(action)
  const timeline = buildTimeline(action)
  const evidenceNewestFirst = [...action.evidence].sort((a, b) =>
    b.timestamp.localeCompare(a.timestamp),
  )

  const isFinished = action.status === 'completed' || action.status === 'cancelled'
  const urgent = isUrgent(action)

  return (
    <div className="detail-view">
      <button type="button" className="back-link" onClick={onBack}>
        <span aria-hidden="true">‹</span> {backLabel}
      </button>

      <div className="detail-status">
        <StatusControl status={action.status} onChange={onStatusChange} persistedStatuses={persistedStatuses} />
        {correctedLocally && (
          <span className="local-note">Corrected locally — not saved to any backend.</span>
        )}
        {persistedStatuses !== undefined && persistedStatuses.includes('completed') && !correctedLocally && (
          <span className="local-note">Done/Cancelled are saved to the backend.</span>
        )}
      </div>

      <h1 className="detail-title">{action.goal}</h1>

      {action.recommended === true && action.recommendationReason !== undefined && (
        <p className="recommended-line">
          <span className="recommended-dot" aria-hidden="true" /> Recommended · {action.recommendationReason}
        </p>
      )}

      <div className="detail-meta">
        {action.deadline !== undefined && (
          <span className={'meta-chip meta-due' + (urgent ? ' meta-urgent' : '')}>
            Due {formatDeadline(action.deadline)}
          </span>
        )}
        {action.waitingSince !== undefined && !isFinished && (
          <span className="meta-chip meta-waiting">Waiting {formatWaitingSince(action.waitingSince)}</span>
        )}
        {isFinished && <span className="meta-chip">Closed</span>}
      </div>

      <section className="detail-block">
        <h2>What needs to happen</h2>
        <p>{action.resolutionCondition}</p>
      </section>

      {action.rationale !== undefined && (
        <section className="detail-block">
          <h2>Why this is here</h2>
          <p>{action.rationale}</p>
        </section>
      )}

      <section className="detail-block">
        <h2>Source</h2>
        {source === undefined ? (
          <p className="detail-muted">No source recorded.</p>
        ) : (
          <div className="source-reference">
            <div className="source-line">
              <span className="source-party">{source.party}</span>
              <span className="source-dot">·</span>
              <span className="source-date">{relativeDay(source.timestamp)}</span>
            </div>
            <p className="source-subject">{source.subject}</p>
            <button
              type="button"
              className="source-link"
              onClick={() => setShowEmail((value) => !value)}
            >
              {showEmail ? 'Hide email' : 'View email'} →
            </button>
            {showEmail && (
              <div className="source-preview">
                <p>“{source.excerpt}”</p>
                <p className="source-preview-meta">
                  {source.direction === 'inbound' ? 'Received from' : 'Sent to'} {source.party} ·{' '}
                  {formatTimestamp(source.timestamp)}
                </p>
                <p className="source-preview-note">
                  Mock evidence preview. Once the backend is connected, this links to the
                  original conversation.
                </p>
              </div>
            )}
          </div>
        )}
      </section>

      <DisclosureSection title="History">
        <EvidenceTimeline events={timeline} />
      </DisclosureSection>

      <DisclosureSection title="Evidence">
        <ul className="evidence-list">
          {evidenceNewestFirst.map((evidence) => (
            <li key={evidence.id} className="evidence-item">
              <span className={'direction-badge dir-' + evidence.direction}>
                {evidence.direction === 'inbound' ? 'IN' : 'OUT'}
              </span>
              <div className="evidence-body">
                <div className="evidence-head">
                  <span className="evidence-party">{evidence.party}</span>
                  <span className="evidence-time">
                    {relativeDay(evidence.timestamp)} · {formatTimestamp(evidence.timestamp)}
                  </span>
                </div>
                <p className="evidence-subject">{evidence.subject}</p>
                <p className="evidence-excerpt">“{evidence.excerpt}”</p>
              </div>
            </li>
          ))}
        </ul>
      </DisclosureSection>
    </div>
  )
}