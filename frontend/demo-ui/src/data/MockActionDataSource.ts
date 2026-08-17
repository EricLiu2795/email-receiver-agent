/**
 * Mock implementation of ActionDataSource backed by local synthetic fixtures.
 *
 * Replaceable by ApiActionDataSource (GET /api/actions) without rewriting UI
 * components: the UI only depends on the ActionDataSource interface and the
 * ActionView / EvidenceView contracts.
 */
import type { ActionDataSource } from '../domain/ActionDataSource'
import type { ActionStatus, ActionView } from '../domain/actionView'
import { demoActions } from './fixtures'

/** Small artificial latency so the demo behaves like a real async fetch. */
const SIMULATED_LATENCY_MS = 120

export class MockActionDataSource implements ActionDataSource {
  /** Mock mode keeps all four lifecycle statuses available as local overrides. */
  persistedStatuses: ActionStatus[] = ['needs_user_action', 'waiting_for_other_party', 'completed', 'cancelled']

  async listActiveActions(): Promise<ActionView[]> {
    await new Promise((resolve) => setTimeout(resolve, SIMULATED_LATENCY_MS))
    // Return copies so callers cannot mutate the fixtures.
    return demoActions.map((action) => ({
      ...action,
      evidence: action.evidence.map((evidence) => ({ ...evidence })),
    }))
  }
}

/** Shared instance for the demo app. */
export const mockActionDataSource: ActionDataSource = new MockActionDataSource()