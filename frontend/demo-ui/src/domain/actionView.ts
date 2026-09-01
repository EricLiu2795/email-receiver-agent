/**
 * Frontend-facing view contract for the Personal Action Agent demo.
 *
 * This is a presentation-layer contract. It deliberately mirrors the stable
 * Action semantics (durable goal, resolution condition, lifecycle status,
 * evidence) WITHOUT exposing internal backend models. UI components depend
 * only on these types and on ActionDataSource.
 */

/**
 * Full Action lifecycle, including the two states that only appear through
 * local human correction in this demo (Done / Cancelled). The data source
 * only ever returns ACTIVE actions (needs_user_action, waiting_for_other_party);
 * completed/cancelled exist here so the demo can demonstrate that the human
 * remains authoritative and may correct the agent-maintained status.
 */
export type ActionStatus =
  | 'needs_user_action'
  | 'waiting_for_other_party'
  | 'completed'
  | 'cancelled'

/** Active operational statuses returned by the data source. */
export type ActiveActionStatus = Extract<ActionStatus, 'needs_user_action' | 'waiting_for_other_party'>

/** Direction of the communication evidence relative to the user. */
export type EvidenceDirection = 'inbound' | 'outbound'

export interface EvidenceView {
  id: string
  direction: EvidenceDirection
  party: string
  subject: string
  /** ISO-8601 timestamp of the evidence. */
  timestamp: string
  excerpt: string
}

export interface ActionView {
  id: string
  /** Durable, user-relevant goal. This is the primary identity of the Action. */
  goal: string
  /** The concrete condition under which the Action is resolved. */
  resolutionCondition: string
  status: ActionStatus
  /** ISO date (yyyy-mm-dd) when the user must act; only for needs_user_action. */
  deadline?: string
  /** ISO-8601 datetime since which the user has been waiting on another party. */
  waitingSince?: string
  /** Concise human-readable reason: why this Action exists / why it matters. */
  rationale?: string
  /** Supporting communication evidence that grounds the current state. */
  evidence: EvidenceView[]
  /**
   * Agent attention recommendation (frontend-only projection, NOT a lifecycle
   * state). Reasons may include approaching deadline, material risk, long
   * waiting duration, likely-to-be-forgotten obligations, or other
   * attention-ranking signals. A future backend computes this; the mock marks
   * it in fixtures.
   */
  recommended?: boolean
  /** Short human reason for the recommendation, when present. */
  recommendationReason?: string
  /** ISO-8601 creation timestamp of the Action (backend-derived). */
  createdAt?: string
  /** ISO-8601 last-update timestamp of the Action (backend-derived). */
  updatedAt?: string
  /** Precision of the deadline: 'date' (yyyy-mm-dd) or 'datetime' (full ISO-8601). */
  dueAtPrecision?: 'date' | 'datetime'
  /** Ordered append-only lifecycle history derived from backend ActionEvents. */
  lifecycleHistory?: LifecycleHistoryEntry[]
}

export interface LifecycleHistoryEntry {
  eventType: 'created' | 'state_transitioned' | 'due_date_updated' | 'user_override' | 'recommendation_recorded'
  /** ISO-8601 occurrence timestamp. */
  occurredAt: string
  origin: 'user' | 'model_plus_application_policy' | 'system_or_migration'
  previousState?: ActionStatus
  resultingState?: ActionStatus
  reason?: string
  reasonCode?: string
  dueDateUpdate?: { operation: 'set' | 'clear'; value?: string }
  /** Number of evidence references attached to the event (no raw bodies). */
  evidenceCount: number
}