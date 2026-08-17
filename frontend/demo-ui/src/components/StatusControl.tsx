import type { ActionStatus } from '../domain/actionView'
import { STATUS_LABELS } from '../lib/status'

interface Props {
  status: ActionStatus
  onChange: (status: ActionStatus) => void
  /** Statuses that can actually be persisted through the active source.
   *  Options outside this set (other than the current status) are disabled. */
  persistedStatuses?: ActionStatus[]
}

const OPTIONS: ActionStatus[] = [
  'needs_user_action',
  'waiting_for_other_party',
  'completed',
  'cancelled',
]

/**
 * Compact status tracker.
 *
 * Mock mode: every option is a local-only override.
 * API mode: Done/Cancelled are persisted human corrections through the backend
 * application boundary; Needs You / Waiting remain disabled because the H4
 * human-correction surface does not expose a generic lifecycle overwrite.
 */
export function StatusControl({ status, onChange, persistedStatuses }: Props) {
  const persistable = persistedStatuses ?? OPTIONS
  const hasDisabledOptions = persistable.length < OPTIONS.length
  return (
    <label className="status-control">
      <span className="sr-only">Status</span>
      <select
        className={'status-select status-' + status}
        value={status}
        aria-label="Change status"
        onChange={(event) => onChange(event.target.value as ActionStatus)}
      >
        {OPTIONS.map((option) => (
          <option
            key={option}
            value={option}
            disabled={option !== status && !persistable.includes(option)}
          >
            {STATUS_LABELS[option]}
          </option>
        ))}
      </select>
      {hasDisabledOptions && (
        <span className="status-hint" title="Needs You / Waiting are not persisted in API mode">
          Done/Cancelled save · Needs You/Waiting demo only
        </span>
      )}
    </label>
  )
}
