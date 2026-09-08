import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiActionDataSource } from '../data/ApiActionDataSource'
import type { ActionView } from '../domain/actionView'

const sampleAction: ActionView = {
  id: 'act-1',
  goal: 'Preserve uncommitted cloud work',
  resolutionCondition: 'Work is preserved before deletion.',
  status: 'needs_user_action',
  deadline: '2099-01-01',
  rationale: 'A necessary next step is owned by you.',
  evidence: [
    { id: 'ev-1', direction: 'inbound', party: 'GitHub', subject: 'Cleanup', timestamp: '2026-08-01T00:00:00Z', excerpt: 'Short snippet' },
  ],
}

describe('ApiActionDataSource', () => {
  beforeEach(() => {
    vi.stubGlobal('fetch', vi.fn())
  })
  afterEach(() => {
    vi.unstubAllGlobals()
  })

  function stubResponse(ok: boolean, payload: unknown, status = 200) {
    ;(globalThis.fetch as ReturnType<typeof vi.fn>).mockResolvedValue({
      ok,
      status,
      statusText: status === 200 ? 'OK' : 'Error',
      json: async () => payload,
    })
  }

  it('parses the API list response into ActionView[]', async () => {
    stubResponse(true, { actions: [sampleAction] })
    const source = new ApiActionDataSource()
    const actions = await source.listActiveActions()
    expect(actions).toHaveLength(1)
    expect(actions[0].id).toBe('act-1')
    expect(actions[0].status).toBe('needs_user_action')
    expect(actions[0].evidence[0].party).toBe('GitHub')
  })

  it('returns an empty list for an empty store', async () => {
    stubResponse(true, { actions: [] })
    const actions = await new ApiActionDataSource().listActiveActions()
    expect(actions).toEqual([])
  })

  it('throws an honest error when the backend is unavailable', async () => {
    stubResponse(false, { error: 'unavailable' }, 500)
    await expect(new ApiActionDataSource().listActiveActions()).rejects.toThrow(/Backend unavailable/)
  })

  it('POSTs complete and cancel to the API', async () => {
    stubResponse(true, { ok: true, status: 'completed' })
    const source = new ApiActionDataSource()
    await source.completeAction('act-1')
    await source.cancelAction('act-1')
    const calls = (globalThis.fetch as ReturnType<typeof vi.fn>).mock.calls
    expect(calls[0][0]).toBe('/api/actions/act-1/complete')
    expect(calls[0][1]?.method).toBe('POST')
    expect(calls[1][0]).toBe('/api/actions/act-1/cancel')
  })

  it('POSTs explicit Assistant retrieval operations without local routing', async () => {
    stubResponse(true, { matches: [sampleAction], summary: 'Found one.' })
    const source = new ApiActionDataSource()
    const result = await source.queryAssistant!({
      operation: 'list_actions',
      state: 'waiting_for_other_party',
      limit: 1,
    })
    expect(result.matches).toEqual([sampleAction])
    const call = (globalThis.fetch as ReturnType<typeof vi.fn>).mock.calls[0]
    expect(call[0]).toBe('/api/assistant/query')
    expect(call[1]?.method).toBe('POST')
    expect(JSON.parse(call[1]?.body as string)).toEqual({
      operation: 'list_actions',
      state: 'waiting_for_other_party',
      limit: 1,
    })
  })

  it('only advertises Done and Cancelled as persistable statuses', () => {
    const source = new ApiActionDataSource()
    expect(source.persistedStatuses).toEqual(['completed', 'cancelled'])
  })

  it('passes normal questions unchanged and preserves answer, mode, and sources', async () => {
    const provenance = [{ sourceType: 'email', sourceId: 'email-1', excerpt: 'Thursday works.' }]
    stubResponse(true, { answer: 'A matching outbound reply was found.', mode: 'agent', provenance, error: null })
    const result = await new ApiActionDataSource().queryAssistant({ query: 'Did I reply to Professor Li?' })
    expect(result.summary).toBe('A matching outbound reply was found.')
    expect(result.mode).toBe('agent')
    expect(result.provenance).toEqual(provenance)
    expect(JSON.parse((globalThis.fetch as ReturnType<typeof vi.fn>).mock.calls[0][1].body)).toEqual({
      query: 'Did I reply to Professor Li?',
    })
  })
})
