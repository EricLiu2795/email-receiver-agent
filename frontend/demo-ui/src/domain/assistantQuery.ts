import type { ActionStatus, ActionView } from './actionView'

/** Explicit read-only retrieval operations exposed by the local Assistant seam. */
export type AssistantOperation =
  | 'list_actions'
  | 'get_action'
  | 'get_action_history'
  | 'search_evidence'
  | 'get_conversation_timeline'

export interface AssistantQueryRequest {
  operation?: AssistantOperation
  state?: ActionStatus
  due_before?: string
  due_after?: string
  action_id?: string
  conversation_id?: string
  query?: string
  previous_queries?: string[]
  limit?: number
}

export interface AssistantProvenanceReference {
  sourceType: 'action' | 'action_event' | 'email'
  sourceId: string
  timestamp?: string | null
  actionId?: string | null
  conversationId?: string | null
  actionEventId?: string | null
  label?: string
  excerpt?: string
  direction?: 'inbound' | 'outbound' | null
}

export interface AssistantQueryResult {
  matches: ActionView[]
  summary: string
  mode?: 'command' | 'agent' | 'mock'
  error?: { code: string; message: string } | null
  kind: 'needs-today' | 'waiting' | 'due-soon' | 'free-text' | 'no-match'
  operation?: AssistantOperation
  provenance?: AssistantProvenanceReference[]
  evidence?: unknown[]
  history?: unknown[]
  timeline?: unknown[]
}
