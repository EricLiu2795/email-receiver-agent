// @vitest-environment jsdom
import { describe, expect, it, vi } from 'vitest'
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import type { ReactElement } from 'react'
import { App } from '../App'
import { ActionRow } from '../components/ActionRow'
import { demoActions } from '../data/fixtures'
import type { ActionDataSource } from '../domain/ActionDataSource'
import type { ActionView } from '../domain/actionView'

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

function changeSelect(select: HTMLSelectElement, value: string) {
  act(() => {
    select.value = value
    select.dispatchEvent(new Event('change', { bubbles: true }))
  })
}

function rowOf(container: HTMLElement, goal: string): HTMLElement {
  const row = [...container.querySelectorAll('li.action-row')].find((li) =>
    li.textContent?.includes(goal),
  )
  if (row === undefined) throw new Error('row not found: ' + goal)
  return row as HTMLElement
}

function sectionOf(container: HTMLElement, title: string): HTMLElement {
  const section = [...container.querySelectorAll('section.board-section')].find((s) =>
    s.querySelector('.section-title')?.textContent?.includes(title),
  )
  if (section === undefined) throw new Error('section not found: ' + title)
  return section as HTMLElement
}

const immediateSource: ActionDataSource = {
  async listActiveActions(): Promise<ActionView[]> {
    return demoActions.map((action) => ({ ...action, evidence: action.evidence.map((e) => ({ ...e })) }))
  },
}

describe('App — selected Assistant snapshot', () => {
  it('opens on Assistant with the four concept tabs and visible state rail', async () => {
    const { container, unmount } = render(<App dataSource={immediateSource} />)
    await act(async () => {})

    expect(container.querySelector('.concept-tab.active')?.textContent).toBe('Assistant')
    expect([...container.querySelectorAll('.concept-tab')].map((tab) => tab.textContent)).toEqual([
      'Inbox',
      'Focus',
      'Assistant',
      'Flow',
    ])
    expect(container.querySelector('.assistant-main')).not.toBeNull()
    expect(container.querySelector('.assistant-panel')).not.toBeNull()
    expect(container.querySelector('.assistant-input')?.getAttribute('placeholder')).toBe(
      'Search your tracked Actions…',
    )
    unmount()
  })
})

describe('ActionRow — three distinct interaction targets', () => {
  it('clicking the completion circle marks Done and does NOT open detail', () => {
    const onOpen = vi.fn()
    const onComplete = vi.fn()
    const onStatusChange = vi.fn()
    const { container, unmount } = render(
      <ActionRow
        action={demoActions[0]}
        onOpen={onOpen}
        onComplete={onComplete}
        onStatusChange={onStatusChange}
      />,
    )
    const row = rowOf(container, demoActions[0].goal)
    const circle = row.querySelector('.completion-circle')
    expect(circle).not.toBeNull()
    click(circle!)
    expect(onComplete).toHaveBeenCalledTimes(1)
    expect(onOpen).not.toHaveBeenCalled()
    expect(onStatusChange).not.toHaveBeenCalled()
    unmount()
  })

  it('clicking the title opens detail and does NOT complete', () => {
    const onOpen = vi.fn()
    const onComplete = vi.fn()
    const onStatusChange = vi.fn()
    const { container, unmount } = render(
      <ActionRow
        action={demoActions[0]}
        onOpen={onOpen}
        onComplete={onComplete}
        onStatusChange={onStatusChange}
      />,
    )
    const row = rowOf(container, demoActions[0].goal)
    const title = row.querySelector('button.row-title')
    expect(title).not.toBeNull()
    click(title!)
    expect(onOpen).toHaveBeenCalledTimes(1)
    expect(onComplete).not.toHaveBeenCalled()
    unmount()
  })

  it('changing the status control does NOT open detail', () => {
    const onOpen = vi.fn()
    const onComplete = vi.fn()
    const onStatusChange = vi.fn()
    const { container, unmount } = render(
      <ActionRow
        action={demoActions[2]}
        onOpen={onOpen}
        onComplete={onComplete}
        onStatusChange={onStatusChange}
      />,
    )
    const row = rowOf(container, demoActions[2].goal)
    const select = row.querySelector('select.status-select') as HTMLSelectElement | null
    expect(select).not.toBeNull()
    changeSelect(select!, 'needs_user_action')
    expect(onStatusChange).toHaveBeenCalledWith('needs_user_action')
    expect(onOpen).not.toHaveBeenCalled()
    unmount()
  })
})

describe('App — unified board interactions', () => {
  it('completing an Action moves it out of active sections into Completed (same screen)', async () => {
    const { container, unmount } = render(
      <App dataSource={immediateSource} initialConcept="legacy-board" />,
    )
    await act(async () => {}) // flush the async data load

    const needsYou = sectionOf(container, 'Needs You')
    expect(needsYou.textContent).toContain('Preserve uncommitted cloud development work')

    const row = rowOf(needsYou, 'Preserve uncommitted cloud development work')
    click(row.querySelector('.completion-circle')!)

    // Same screen: the row left Needs You (and Upcoming) immediately
    const needsYouAfter = sectionOf(container, 'Needs You')
    expect(needsYouAfter.textContent).not.toContain('Preserve uncommitted cloud development work')
    const upcomingAfter = sectionOf(container, 'Recommended')
    expect(upcomingAfter.textContent).not.toContain('Preserve uncommitted cloud development work') // completed Actions leave Recommended too

    // Completed section appears; expand it and find the row
    const completedButton = [...container.querySelectorAll('button.section-toggle')].find((b) =>
      b.textContent?.includes('Completed'),
    )
    expect(completedButton).toBeDefined()
    click(completedButton!)
    const closedList = [...container.querySelectorAll('ul.action-list')].find((ul) =>
      ul.textContent?.includes('Preserve uncommitted cloud development work'),
    )
    expect(closedList).toBeDefined()
    unmount()
  })

  it('Waiting -> Needs You moves the Action between visible sections on the same screen', async () => {
    const { container, unmount } = render(
      <App dataSource={immediateSource} initialConcept="legacy-board" />,
    )
    await act(async () => {})

    const goal = 'Restore normal control of a first-floor light'
    const waiting = sectionOf(container, 'Waiting')
    expect(waiting.textContent).toContain(goal)
    expect(sectionOf(container, 'Needs You').textContent).not.toContain(goal)

    const row = rowOf(waiting, goal)
    changeSelect(row.querySelector('select.status-select') as HTMLSelectElement, 'needs_user_action')

    expect(sectionOf(container, 'Waiting').textContent).not.toContain(goal)
    expect(sectionOf(container, 'Needs You').textContent).toContain(goal)
    unmount()
  })

  it('clicking the Action body opens the detail view', async () => {
    const { container, unmount } = render(
      <App dataSource={immediateSource} initialConcept="legacy-board" />,
    )
    await act(async () => {})

    const row = rowOf(container, 'Restore reliable cloud backup and synchronization')
    click(row.querySelector('button.row-title')!)

    expect(container.querySelector('.detail-view')).not.toBeNull()
    expect(container.textContent).toContain('What needs to happen')
    unmount()
  })
})
