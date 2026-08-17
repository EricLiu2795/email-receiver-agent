import { describe, expect, it } from 'vitest'
import { renderToString } from 'react-dom/server'
import { App } from '../App'
import { Board } from '../components/Board'
import { ActionDetail } from '../components/ActionDetail'
import { demoActions } from '../data/fixtures'
import { boardSections, isRecommended, isUrgent } from '../domain/categories'
import { effectiveStatus, STATUS_LABELS, statusLabel, type StatusOverrides } from '../lib/status'
import type { ActionView } from '../domain/actionView'

const noRecommendations: ActionView[] = demoActions.map((a) => ({ ...a, recommended: false, recommendationReason: undefined }))

describe('App shell', () => {
  it('renders the loading state on first render (data arrives async)', () => {
    const html = renderToString(<App />)
    expect(html).toContain('Loading')
  })
})

describe('Level 1 — unified Board renders all primary sections on ONE screen', () => {
  it('shows Recommended, Needs You, and Waiting together, with no category navigation', () => {
    const html = renderToString(<Board actions={demoActions} onOpenAction={() => {}} onComplete={() => {}} onStatusChange={() => {}} onRefresh={() => {}} refreshing={false} />)
    expect(html).toContain('Recommended')
    expect(html).toContain('Needs You')
    expect(html).toContain('Waiting')
    expect(html).not.toContain('back-link')
  })

  it('shows an Action in Recommended AND its lifecycle section (projection independence)', () => {
    const html = renderToString(<Board actions={demoActions} onOpenAction={() => {}} onComplete={() => {}} onStatusChange={() => {}} onRefresh={() => {}} refreshing={false} />)
    const occurrences = (html.match(/Preserve uncommitted cloud development work/g) ?? []).length
    expect(occurrences).toBe(2) // once under Recommended, once under Needs You
    // a Waiting Action can also be Recommended
    const lockOccurrences = (html.match(/Establish a unique secure room-lock password/g) ?? []).length
    expect(lockOccurrences).toBe(2) // once under Recommended, once under Waiting
  })

  it('hides the Recommended section entirely when there are no recommendations', () => {
    const html = renderToString(<Board actions={noRecommendations} onOpenAction={() => {}} onComplete={() => {}} onStatusChange={() => {}} onRefresh={() => {}} refreshing={false} />)
    expect(html).not.toContain('Recommended')
  })

  it('hides the Completed section until something is closed', () => {
    const html = renderToString(<Board actions={demoActions} onOpenAction={() => {}} onComplete={() => {}} onStatusChange={() => {}} onRefresh={() => {}} refreshing={false} />)
    expect(html).not.toContain('Completed')
  })
})

describe('Board section derivation (pure logic)', () => {
  it('marks exactly the recommended fixtures (small projection)', () => {
    const s = boardSections(demoActions)
    expect(s.recommended.map((a) => a.id)).toEqual([
      'act-cloud-workspace',
      'act-backup-sync',
      'act-room-lock-password',
    ])
    expect(s.recommended.length).toBeLessThanOrEqual(3)
  })

  it('Recommended is independent of lifecycle: a Waiting Action can be Recommended', () => {
    const s = boardSections(demoActions)
    expect(s.recommended.some((a) => a.id === 'act-room-lock-password')).toBe(true)
    expect(s.waiting.some((a) => a.id === 'act-room-lock-password')).toBe(true)
    expect(isRecommended(demoActions[3])).toBe(true) // room-lock, status waiting_for_other_party
  })

  it('Waiting -> Needs You moves the Action between visible sections', () => {
    const overrides: StatusOverrides = { 'act-light-control': 'needs_user_action' }
    const effective = demoActions.map((a) => ({ ...a, status: effectiveStatus(a, overrides) }))
    const s = boardSections(effective)
    expect(s.waiting.map((a) => a.id)).not.toContain('act-light-control')
    expect(s.needsYou.map((a) => a.id)).toContain('act-light-control')
  })

  it('completed Actions leave active AND recommended sections and enter closed', () => {
    const overrides: StatusOverrides = { 'act-cloud-workspace': 'completed' }
    const effective = demoActions.map((a) => ({ ...a, status: effectiveStatus(a, overrides) }))
    const s = boardSections(effective)
    expect(s.needsYou.map((a) => a.id)).not.toContain('act-cloud-workspace')
    expect(s.recommended.map((a) => a.id)).not.toContain('act-cloud-workspace')
    expect(s.closed.map((a) => a.id)).toContain('act-cloud-workspace')
  })

  it('red urgency is reserved for real approaching deadlines', () => {
    const cloud = demoActions.find((a) => a.id === 'act-cloud-workspace')
    const backup = demoActions.find((a) => a.id === 'act-backup-sync')
    expect(cloud).toBeDefined()
    expect(backup).toBeDefined()
    expect(isUrgent(cloud!)).toBe(true)   // deadline in 2 days
    expect(isUrgent(backup!)).toBe(false) // no deadline
  })
})

describe('Lifecycle enum stays closed (Recommended is NOT a status)', () => {
  it('exposes exactly the four lifecycle statuses', () => {
    expect(Object.keys(STATUS_LABELS).sort()).toEqual([
      'cancelled',
      'completed',
      'needs_user_action',
      'waiting_for_other_party',
    ])
    expect(Object.keys(STATUS_LABELS)).not.toContain('recommended')
    expect(statusLabel('needs_user_action')).toBe('Needs You')
    expect(statusLabel('waiting_for_other_party')).toBe('Waiting')
    expect(statusLabel('completed')).toBe('Done')
    expect(statusLabel('cancelled')).toBe('Cancelled')
  })
})

describe('Level 2 — ACTION DETAIL progressive disclosure', () => {
  it('prioritizes title/status/actions and keeps History + Evidence collapsed', () => {
    const action = demoActions[0]
    const html = renderToString(
      <ActionDetail action={action} backLabel="All Actions" correctedLocally={false} onBack={() => {}} onStatusChange={() => {}} />,
    )
    expect(html).toContain(action.goal)
    expect(html).toContain('What needs to happen')
    expect(html).toContain('Why this is here')
    expect(html).toContain('Source')
    expect(html).toContain('History')
    expect(html).toContain('Evidence')
    expect(html).not.toContain(action.evidence[0].excerpt)
  })

  it('shows the recommendation reason in violet on recommended Actions', () => {
    const action = demoActions[0]
    expect(action.recommended).toBe(true)
    const html = renderToString(
      <ActionDetail action={action} backLabel="All Actions" correctedLocally={false} onBack={() => {}} onStatusChange={() => {}} />,
    )
    expect(html).toContain('Recommended ·')
    expect(html).toContain(action.recommendationReason!)
  })

  it('renders a compact source reference (party, subject, View email)', () => {
    const action = demoActions[0]
    const html = renderToString(
      <ActionDetail action={action} backLabel="All Actions" correctedLocally={false} onBack={() => {}} onStatusChange={() => {}} />,
    )
    expect(html).toContain('Cloud provider')
    expect(html).toContain('Cleanup: no export extension')
    expect(html).toContain('View email')
  })
})