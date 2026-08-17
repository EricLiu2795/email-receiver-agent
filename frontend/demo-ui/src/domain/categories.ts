/**
 * Section model for the unified board (single screen).
 *
 * Recommended is an AGENT ATTENTION PROJECTION — it is not a lifecycle state.
 * An Action can be Recommended AND Needs You, or Recommended AND Waiting:
 * lifecycle = responsibility, recommended = attention ranking. Reasons may
 * include approaching deadline, material risk, long waiting duration,
 * likely-to-be-forgotten obligations, or other signals.
 *
 * closed groups completed + cancelled Actions, shown as a secondary section.
 */
import type { ActionView } from './actionView'
import { isApproaching } from '../lib/format'

/** True when the agent marks this Action as worth the user's attention. */
export function isRecommended(action: ActionView): boolean {
  return action.recommended === true
}

/** True when a deadline is near — red is reserved for this real urgency/risk. */
export function isUrgent(action: ActionView, windowDays = 7): boolean {
  return action.deadline !== undefined && isApproaching(action.deadline, windowDays)
}

export interface BoardSections {
  /** Agent attention projection. Only active Actions appear here; kept small. */
  recommended: ActionView[]
  needsYou: ActionView[]
  waiting: ActionView[]
  /** Done or cancelled — secondary, collapsed by default. */
  closed: ActionView[]
}

export function boardSections(actions: ActionView[]): BoardSections {
  const active = actions.filter(
    (a) => a.status === 'needs_user_action' || a.status === 'waiting_for_other_party',
  )
  return {
    recommended: active.filter(isRecommended),
    needsYou: actions.filter((a) => a.status === 'needs_user_action'),
    waiting: actions.filter((a) => a.status === 'waiting_for_other_party'),
    closed: actions.filter((a) => a.status === 'completed' || a.status === 'cancelled'),
  }
}