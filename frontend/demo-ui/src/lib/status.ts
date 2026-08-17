/**
 * User-facing status vocabulary and local user-correction semantics.
 *
 * Domain -> UI mapping (the UI never shows implementation terms):
 *   needs_user_action       -> "Needs You"
 *   waiting_for_other_party -> "Waiting"
 *   completed               -> "Done"
 *   cancelled               -> "Cancelled"
 *
 * Status changes are LOCAL frontend state only in this mock demo. They are
 * intentionally not persisted and must not imply backend mutation. The
 * interaction exists to demonstrate: AI maintains, human corrects.
 */
import type { ActionStatus, ActionView } from '../domain/actionView'

export const STATUS_LABELS: Record<ActionStatus, string> = {
  needs_user_action: 'Needs You',
  waiting_for_other_party: 'Waiting',
  completed: 'Done',
  cancelled: 'Cancelled',
}

export function statusLabel(status: ActionStatus): string {
  return STATUS_LABELS[status]
}

export type StatusOverrides = Record<string, ActionStatus>

/** Effective status after applying local human corrections. */
export function effectiveStatus(action: ActionView, overrides: StatusOverrides): ActionStatus {
  return overrides[action.id] ?? action.status
}
