import type { TimelineEvent } from '../lib/timeline'
import { formatTimestamp, relativeDay } from '../lib/format'

export function EvidenceTimeline({ events }: { events: TimelineEvent[] }) {
  return (
    <ol className="timeline">
      {events.map((event) => (
        <li key={event.id} className={'timeline-item ' + event.kind}>
          <span className="timeline-dot" aria-hidden="true" />
          <div className="timeline-body">
            <div className="timeline-head">
              {event.kind === 'derived' ? (
                <span className="timeline-title">{event.label}</span>
              ) : (
                <span className="timeline-title">
                  {event.direction === 'inbound' ? 'Received from' : 'Sent to'} {event.party}
                </span>
              )}
              <span className="timeline-day">
                {relativeDay(event.timestamp)} · {formatTimestamp(event.timestamp)}
              </span>
            </div>
            {event.kind === 'evidence' ? (
              <>
                <p className="timeline-subject">{event.subject}</p>
                <p className="timeline-excerpt">“{event.excerpt}”</p>
              </>
            ) : (
              <p className="timeline-excerpt">{event.detail}</p>
            )}
          </div>
        </li>
      ))}
    </ol>
  )
}
