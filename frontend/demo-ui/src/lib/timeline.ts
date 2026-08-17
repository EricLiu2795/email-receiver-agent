/**
 * Derived Evidence / lifecycle timeline for one Action.
 *
 * Nothing here is fabricated: evidence events come straight from
 * ActionView.evidence (chronological), and the lifecycle marker is derived
 * from the Action's own status / deadline / waitingSince fields.
 */
import type { ActionView, EvidenceView } from '../domain/actionView'

export type TimelineEvent =
  | {
      kind: 'evidence'
      id: string
      direction: 'inbound' | 'outbound'
      party: string
      subject: string
      timestamp: string
      excerpt: string
    }
  | {
      kind: 'derived'
      id: string
      label: string
      timestamp: string
      detail: string
    }

/** Latest inbound evidence party — used as the "other party" for waiting actions. */
export function otherPartyOf(action: ActionView): string {
  const inbound = action.evidence.filter((e) => e.direction === 'inbound')
  if (inbound.length === 0) return 'Another party'
  const latest = inbound.reduce((a, b) => (a.timestamp > b.timestamp ? a : b))
  return latest.party
}

/** Current responsibility derived for presentation: the user, or the other party. */

/** Latest inbound evidence — the compact "Source" reference for the detail view. */
export function primarySourceOf(action: ActionView): EvidenceView | undefined {
  const inbound = action.evidence.filter((e) => e.direction === 'inbound')
  if (inbound.length === 0) return undefined
  return inbound.reduce((a, b) => (a.timestamp > b.timestamp ? a : b))
}

export function currentOwnerOf(action: ActionView): string {
  return action.status === 'needs_user_action' ? 'You' : otherPartyOf(action)
}

/** Chronological timeline: evidence events plus one derived lifecycle marker. */
export function buildTimeline(action: ActionView): TimelineEvent[] {
  const evidence = [...action.evidence].sort((a, b) =>
    a.timestamp.localeCompare(b.timestamp),
  )
  const events: TimelineEvent[] = evidence.map((e) => ({
    kind: 'evidence',
    id: e.id,
    direction: e.direction,
    party: e.party,
    subject: e.subject,
    timestamp: e.timestamp,
    excerpt: e.excerpt,
  }))

  // Derived lifecycle marker (no fabrication — only fields on the contract).
  if (action.status === 'waiting_for_other_party') {
    events.push({
      kind: 'derived',
      id: 'derived-waiting',
      label: 'Waiting on ' + otherPartyOf(action),
      timestamp: action.waitingSince ?? evidence.at(-1)?.timestamp ?? '',
      detail:
        'State maintained from evidence; the resolution condition is not yet met.',
    })
  } else {
    events.push({
      kind: 'derived',
      id: 'derived-needs-action',
      label: action.deadline ? 'Deadline approaching' : 'Needs your action',
      timestamp: evidence.at(-1)?.timestamp ?? '',
      detail: action.deadline
        ? 'Resolution must be completed before the deadline.'
        : 'The resolution condition requires your action.',
    })
  }
  return events
}