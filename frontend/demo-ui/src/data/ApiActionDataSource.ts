/**
 * API-backed implementation of ActionDataSource.
 *
 * Talks to the thin local Personal Action API through the Vite dev proxy
 * (/api -> http://127.0.0.1:8765) or an explicit VITE_API_BASE_URL. It never
 * exposes backend internals: responses already conform to the frontend
 * ActionView / EvidenceView contracts produced by the backend mapper.
 *
 * API mode NEVER silently falls back to mock: if the backend is unavailable
 * the error is surfaced honestly so the developer knows to start the API.
 */
import type { ActionDataSource } from '../domain/ActionDataSource'
import type { ActionStatus, ActionView } from './../domain/actionView'
import type { AssistantQueryRequest, AssistantQueryResult } from '../domain/assistantQuery'

/** Empty base = same-origin through the Vite proxy; override with an absolute URL. */
const API_BASE = (import.meta.env.VITE_API_BASE_URL as string | undefined) ?? ''

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(API_BASE + path, {
    headers: { 'Content-Type': 'application/json' },
    ...init,
  })
  if (!response.ok) {
    throw new Error('API ' + response.status + ' ' + response.statusText)
  }
  return (await response.json()) as T
}

export class ApiActionDataSource implements ActionDataSource {
  /** Only Done and Cancelled are persistable through the H4 human-correction surface. */
  persistedStatuses: ActionStatus[] = ['completed', 'cancelled']

  async listActiveActions(): Promise<ActionView[]> {
    try {
      const data = await request<{ actions: ActionView[] }>('/api/actions')
      return data.actions
    } catch (err) {
      const detail = err instanceof Error ? err.message : String(err)
      throw new Error('Backend unavailable — start the local API server (see README). ' + detail)
    }
  }

  async completeAction(id: string): Promise<void> {
    await request<{ ok: boolean }>('/api/actions/' + encodeURIComponent(id) + '/complete', {
      method: 'POST',
    })
  }

  async cancelAction(id: string): Promise<void> {
    await request<{ ok: boolean }>('/api/actions/' + encodeURIComponent(id) + '/cancel', {
      method: 'POST',
    })
  }

  async queryAssistant(queryRequest: AssistantQueryRequest): Promise<AssistantQueryResult> {
    try {
      const data = await request<AssistantApiResponse>('/api/assistant/query', {
        method: 'POST',
        body: JSON.stringify(queryRequest),
      })
      const matches = data.matches ?? data.actions ?? []
      return {
        matches,
        summary: data.answer ?? data.summary ?? (matches.length > 0 ? `Found ${matches.length} matching Actions.` : 'No matching Actions found.'),
        mode: data.mode,
        error: data.error,
        kind: queryRequest.operation === 'list_actions' && queryRequest.state === 'waiting_for_other_party'
          ? 'waiting'
          : queryRequest.operation === 'list_actions' && queryRequest.state === 'needs_user_action'
            ? 'needs-today'
            : queryRequest.operation === 'list_actions' && queryRequest.due_after !== undefined && queryRequest.due_before !== undefined
              ? 'due-soon'
            : queryRequest.operation === 'search_evidence'
              ? (matches.length > 0 ? 'free-text' : 'no-match')
              : (matches.length > 0 ? 'free-text' : 'no-match'),
        operation: queryRequest.operation,
        provenance: data.provenance,
        evidence: data.evidence,
        history: data.history,
        timeline: data.timeline,
      }
    } catch (err) {
      const detail = err instanceof Error ? err.message : String(err)
      throw new Error('Assistant retrieval failed â€” ' + detail)
    }
  }
}

interface AssistantApiResponse {
  answer?: string
  mode?: 'command' | 'agent'
  error?: { code: string; message: string } | null
  matches?: ActionView[]
  actions?: ActionView[]
  summary?: string
  provenance?: AssistantQueryResult['provenance']
  evidence?: unknown[]
  history?: unknown[]
  timeline?: unknown[]
}

/** Shared instance for the demo app when VITE_ACTION_SOURCE=api (default). */
export const apiActionDataSource: ActionDataSource = new ApiActionDataSource()
