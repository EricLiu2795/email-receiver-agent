// @vitest-environment jsdom
import { describe, expect, it, vi } from 'vitest'
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import type { ReactElement } from 'react'
import { App } from '../App'
import { StatusControl } from '../components/StatusControl'
import type { ActionDataSource } from '../domain/ActionDataSource'
import type { ActionStatus, ActionView } from '../domain/actionView'

;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true

function render(element: ReactElement) {
  const container = document.createElement('div')
  document.body.appendChild(container)
  const root = createRoot(container)
  act(() => {
    root.render(element)
  })
  return {
    container,
    unmount: () => {
      act(() => root.unmount())
      container.remove()
    },
  }
}

function click(element: Element) {
  act(() => {
    element.dispatchEvent(new MouseEvent('click', { bubbles: true }))
  })
}

const apiAction: ActionView = {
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

class FakeApiSource implements ActionDataSource {
  persistedStatuses: ActionStatus[] = ['completed', 'cancelled']
  completeAction = vi.fn(async () => {
    this.completed = true
  })
  cancelAction = vi.fn(async () => {})
  private completed = false

  async listActiveActions(): Promise<ActionView[]> {
    return [this.completed ? { ...apiAction, status: 'completed' as const } : apiAction]
  }
}

describe('API mode', () => {
  it('disables non-persistable status options in the control', () => {
    const { container, unmount } = render(
      <StatusControl status="needs_user_action" persistedStatuses={['completed', 'cancelled']} onChange={() => {}} />,
    )
    const select = container.querySelector('select') as HTMLSelectElement
    const waiting = [...select.querySelectorAll('option')].find((o) => o.value === 'waiting_for_other_party')
    const done = [...select.querySelectorAll('option')].find((o) => o.value === 'completed')
    const current = [...select.querySelectorAll('option')].find((o) => o.value === 'needs_user_action')
    expect(waiting?.disabled).toBe(true)
    expect(done?.disabled).toBe(false)
    expect(current?.disabled).toBe(false) // current status stays visible
    unmount()
  })

  it('persists Done through the API source and refreshes the board', async () => {
    const source = new FakeApiSource()
    const { container, unmount } = render(<App dataSource={source} initialConcept="legacy-board" />)
    await act(async () => {})
    const row = [...container.querySelectorAll('li.action-row')].find((li) =>
      li.textContent?.includes('Preserve uncommitted cloud work'),
    )
    expect(row).toBeDefined()
    click(row!.querySelector('.completion-circle')!)
    await act(async () => {})
    expect(source.completeAction).toHaveBeenCalledWith('act-1')
    expect(container.textContent).toContain('Completed') // completed section now present
    unmount()
  })

  it('refresh button re-fetches from the backend', async () => {
    let calls = 0
    const source: ActionDataSource = {
      persistedStatuses: ['completed', 'cancelled'],
      async listActiveActions() {
        calls += 1
        return [apiAction]
      },
    }
    const { container, unmount } = render(<App dataSource={source} initialConcept="legacy-board" />)
    await act(async () => {})
    expect(calls).toBe(1)
    const refresh = [...container.querySelectorAll('button')].find((b) => b.textContent === 'Refresh')
    expect(refresh).toBeDefined()
    click(refresh!)
    await act(async () => {})
    expect(calls).toBe(2)
    unmount()
  })
})