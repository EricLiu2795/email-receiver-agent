import type { ActionView } from '../domain/actionView'
import type { ActionStatus } from '../domain/actionView'
import { formatDeadline, formatWaitingSince } from '../lib/format'
import { isUrgent } from '../domain/categories'
import { StatusControl } from './StatusControl'

interface Props {
  action: ActionView
  onOpen: () => void
  onComplete: () => void
  onStatusChange: (status: ActionStatus) => void
  persistedStatuses?: ActionStatus[]
  canUncomplete?: boolean
}

/**
 * One todo-style row with THREE distinct, non-overlapping interaction targets:
 *
 *  LEFT   completion circle  -> mark Done (persisted in API mode; toggles in mock)
 *  CENTER title/body         -> open Action Detail
 *  RIGHT  status control     -> human lifecycle correction (persisted subset)
 */
export function ActionRow({ action, onOpen, onComplete, onStatusChange, persistedStatuses, canUncomplete = true }: Props) {
  const isCompleted = action.status === 'completed'
  const isCancelled = action.status === 'cancelled'
  const isClosed = isCompleted || isCancelled
  const urgent = isUrgent(action)

  let meta: string | null = null
  if (action.deadline !== undefined) meta = 'Due ' + formatDeadline(action.deadline)
  else if (action.waitingSince !== undefined && !isClosed) meta = 'Waiting ' + formatWaitingSince(action.waitingSince)

  const circleTitle = isCompleted
    ? (canUncomplete ? 'Mark as not done' : 'Done — persisted')
    : 'Mark as done'

  return (
    <li className={'action-row' + (isClosed ? ' is-finished' : '')} data-status={action.status}>
      <button
        type="button"
        className={'completion-circle' + (isCompleted ? ' is-completed' : '')}
        aria-label={circleTitle}
        title={circleTitle}
        onClick={onComplete}
      >
        {isCompleted ? '✓' : isCancelled ? '—' : ''}
      </button>
      <div className="row-main">
        <button type="button" className="row-title" onClick={onOpen}>
          {action.goal}
        </button>
        {meta !== null && (
          <span className={'row-meta' + (urgent ? ' row-meta-urgent' : '')}>{meta}</span>
        )}
      </div>
      <StatusControl status={action.status} onChange={onStatusChange} persistedStatuses={persistedStatuses} />
    </li>
  )
}
