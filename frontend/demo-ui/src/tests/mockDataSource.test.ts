import { describe, expect, it } from 'vitest'
import { mockActionDataSource } from '../data/MockActionDataSource'
import { demoActions } from '../data/fixtures'
import type { ActionView } from '../domain/actionView'

describe('MockActionDataSource (data boundary contract)', () => {
  it('returns only active operational Actions (no dormant processes)', async () => {
    const actions = await mockActionDataSource.listActiveActions()
    expect(actions.length).toBe(demoActions.length)
    expect(actions.length).toBeGreaterThanOrEqual(5)
    for (const action of actions) {
      expect(['needs_user_action', 'waiting_for_other_party']).toContain(action.status)
    }
    // The dormant "application received" pattern must never appear on the board.
    expect(actions.some((a) => a.goal.toLowerCase().includes('application received'))).toBe(false)
  })

  it('exposes exactly the ActionView contract fields', async () => {
    const actions = await mockActionDataSource.listActiveActions()
    const action: ActionView = actions[0]
    expect(typeof action.id).toBe('string')
    expect(typeof action.goal).toBe('string')
    expect(typeof action.resolutionCondition).toBe('string')
    expect(typeof action.status).toBe('string')
    expect(Array.isArray(action.evidence)).toBe(true)
    // optional fields typed correctly when present
    if (action.deadline !== undefined) expect(typeof action.deadline).toBe('string')
    if (action.waitingSince !== undefined) expect(typeof action.waitingSince).toBe('string')
    if (action.rationale !== undefined) expect(typeof action.rationale).toBe('string')
  })

  it('grounds every Action in at least one evidence item with the EvidenceView shape', async () => {
    const actions = await mockActionDataSource.listActiveActions()
    for (const action of actions) {
      expect(action.evidence.length).toBeGreaterThan(0)
      for (const evidence of action.evidence) {
        expect(typeof evidence.id).toBe('string')
        expect(['inbound', 'outbound']).toContain(evidence.direction)
        expect(typeof evidence.party).toBe('string')
        expect(typeof evidence.subject).toBe('string')
        expect(Number.isNaN(Date.parse(evidence.timestamp))).toBe(false)
        expect(typeof evidence.excerpt).toBe('string')
      }
    }
  })

  it('uses unique Action ids and returns defensive copies', async () => {
    const actions = await mockActionDataSource.listActiveActions()
    const ids = actions.map((a) => a.id)
    expect(new Set(ids).size).toBe(ids.length)
    const first = actions[0]
    first.goal = 'mutated'
    const again = await mockActionDataSource.listActiveActions()
    expect(again[0].goal).not.toBe('mutated')
  })

  it('separates the two lifecycle statuses used by the board', async () => {
    const actions = await mockActionDataSource.listActiveActions()
    const needsYou = actions.filter((a) => a.status === 'needs_user_action')
    const waiting = actions.filter((a) => a.status === 'waiting_for_other_party')
    expect(needsYou.length).toBe(2)
    expect(waiting.length).toBe(3)
  })
})
