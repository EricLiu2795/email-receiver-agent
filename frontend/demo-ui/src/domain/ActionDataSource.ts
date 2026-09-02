/**
 * Repository boundary between the UI and the source of Actions.
 *
 * UI components consume Actions exclusively through this interface, so the
 * mock implementation and the API-backed implementation are interchangeable:
 *
 *   MockActionDataSource  -> local synthetic fixtures (interview/demo fallback)
 *   ApiActionDataSource   -> thin local HTTP API (GET/POST /api/actions)
 *
 * The board only ever renders ACTIVE operational Actions. Passive / dormant
 * processes (e.g. "application received") are intentionally excluded here.
 *
 * Mutations: a data source MAY expose completeAction/cancelAction (persisted
 * human corrections through the backend application boundary). When absent,
 * the UI falls back to local-only status overrides. persistedStatuses lists
 * which lifecycle statuses can actually be persisted through this source.
 */
import type { ActionStatus, ActionView } from './actionView'
import type { AssistantQueryRequest, AssistantQueryResult } from './assistantQuery'

export interface ActionDataSource {
  /** Active operational Actions to display on the board. */
  listActiveActions(): Promise<ActionView[]>
  /** Persist a human "mark Done" correction (optional). */
  completeAction?(id: string): Promise<void>
  /** Persist a human "cancel" correction (optional). */
  cancelAction?(id: string): Promise<void>
  /** Optional explicit read-only Assistant retrieval seam. */
  queryAssistant?(request: AssistantQueryRequest): Promise<AssistantQueryResult>
  /** Lifecycle statuses that can be persisted through this source. */
  persistedStatuses?: ActionStatus[]
}
