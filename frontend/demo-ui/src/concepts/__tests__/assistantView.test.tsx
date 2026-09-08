// @vitest-environment jsdom
import { describe, expect, it, vi } from 'vitest'
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import type { ReactElement } from 'react'
import { AssistantView, answerQuery } from '../AssistantView'
import type { ActionView } from '../../domain/actionView'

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

function inputOf(container: HTMLElement): HTMLInputElement {
  const input = container.querySelector<HTMLInputElement>('input.assistant-input')
  if (input === null) throw new Error('assistant input not found')
  return input
}

// React overrides the value property on controlled inputs; setting .value
// directly updates the DOM but not React state. Use the native setter.
function setInputValue(input: HTMLInputElement, value: string) {
  const setter = Object.getOwnPropertyDescriptor(
    HTMLInputElement.prototype,
    'value',
  )?.set
  if (!setter) throw new Error('native value setter unavailable')
  setter.call(input, value)
}

function submitQuery(container: HTMLElement, query: string) {
  const form = container.querySelector('form.assistant-composer')
  const input = inputOf(container)
  if (form === null) throw new Error('composer not found')
  act(() => {
    setInputValue(input, query)
    input.dispatchEvent(new Event('input', { bubbles: true }))
  })
  act(() => {
    form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }))
  })
}

function todayPlus(days: number): string {
  const d = new Date()
  d.setDate(d.getDate() + days)
  return d.toISOString().slice(0, 10)
}

function makeAction(
  overrides: Partial<ActionView>,
  evidence = [
    {
      id: 'e-1',
      direction: 'inbound' as const,
      party: 'Acme HR',
      subject: 'Benefits enrollment',
      timestamp: '2026-08-20T09:00:00Z',
      excerpt: 'Please confirm your benefits selection.',
    },
  ],
): ActionView {
  return {
    id: 'a-1',
    goal: 'Default goal',
    resolutionCondition: 'Resolved when the default condition holds',
    status: 'needs_user_action',
    evidence,
    ...overrides,
  }
}

const fixtures: ActionView[] = [
  makeAction({
    id: 'a-needs',
    goal: 'Sign the lease renewal',
    status: 'needs_user_action',
    deadline: todayPlus(2),
    rationale: 'Landlord requires a signed copy before the term ends.',
  }),
  makeAction({
    id: 'a-waiting',
    goal: 'Await visa appointment confirmation',
    status: 'waiting_for_other_party',
    waitingSince: '2026-08-18T08:00:00Z',
    evidence: [
      {
        id: 'e-2',
        direction: 'outbound',
        party: 'Consulate',
        subject: 'Appointment request',
        timestamp: '2026-08-18T08:00:00Z',
        excerpt: 'Requesting an appointment slot for September.',
      },
    ],
  }),
  makeAction(
    {
      id: 'a-due-soon-only',
      goal: 'Pay quarterly tax estimate',
      status: 'needs_user_action',
      deadline: todayPlus(6),
    },
    [
      {
        id: 'e-3',
        direction: 'inbound',
        party: 'Tax Service',
        subject: 'Quarterly reminder',
        timestamp: '2026-08-19T09:00:00Z',
        excerpt: 'Your quarterly payment window closes shortly.',
      },
    ],
  ),
  makeAction(
    {
      id: 'a-far-deadline',
      goal: 'Renew passport far out',
      status: 'needs_user_action',
      deadline: todayPlus(40),
    },
    [
      {
        id: 'e-4',
        direction: 'inbound',
        party: 'Passport Office',
        subject: 'Renewal eligibility',
        timestamp: '2026-08-15T09:00:00Z',
        excerpt: 'You may schedule a renewal appointment next month.',
      },
    ],
  ),
  // Fourth active-with-deadline action so the panel's top-3 upcoming slice
  // has something legitimate to exclude.
  makeAction(
    {
      id: 'a-far-future',
      goal: 'Plan annual insurance review',
      status: 'needs_user_action',
      deadline: todayPlus(90),
    },
    [
      {
        id: 'e-5',
        direction: 'inbound',
        party: 'Insurance Co',
        subject: 'Annual review window',
        timestamp: '2026-08-10T09:00:00Z',
        excerpt: 'Your policy review period opens later this year.',
      },
    ],
  ),
]

describe('answerQuery — deterministic local filtering', () => {
  it('matches needs-today queries to needs_user_action actions only', () => {
    const result = answerQuery(fixtures, '/today')
    expect(result.kind).toBe('needs-today')
    expect(result.matches.map((a) => a.id).sort()).toEqual(['a-due-soon-only', 'a-far-deadline', 'a-far-future', 'a-needs'])
  })

  it('matches waiting queries to waiting_for_other_party actions', () => {
    const result = answerQuery(fixtures, '/waiting')
    expect(result.kind).toBe('waiting')
    expect(result.matches.map((a) => a.id)).toEqual(['a-waiting'])
  })

  it('matches due-soon queries to deadlines within 7 days only', () => {
    const result = answerQuery(fixtures, '/due')
    expect(result.kind).toBe('due-soon')
    expect(result.matches.map((a) => a.id)).toEqual(['a-needs', 'a-due-soon-only'])
  })

  it('free-text matches substring across goal, party, subject, and excerpt', () => {
    expect(answerQuery(fixtures, 'lease').matches.map((a) => a.id)).toEqual(['a-needs'])
    expect(answerQuery(fixtures, 'Consulate').matches.map((a) => a.id)).toEqual(['a-waiting'])
    expect(answerQuery(fixtures, 'benefits selection').matches.map((a) => a.id)).toEqual(['a-needs'])
  })

  it('returns no-match with empty matches for unknown text', () => {
    const result = answerQuery(fixtures, 'zzz-nothing-matches')
    expect(result.kind).toBe('no-match')
    expect(result.matches).toEqual([])
    expect(result.summary).toContain('No matching Actions found.')
  })
})

function baseProps() {
  return {
    actions: fixtures,
    onComplete: vi.fn(),
    onCancel: vi.fn(),
    onSelect: vi.fn(),
    selectedId: null,
    loading: false,
    error: null as string | null,
    onRetry: vi.fn(),
  }
}

describe('AssistantView transcript', () => {
  it('renders grounded prose and safe expandable sources without interpreting HTML', async () => {
    const props = {
      ...baseProps(),
      queryAssistant: vi.fn(async () => ({
        matches: [], kind: 'free-text' as const, mode: 'agent' as const,
        summary: 'The retrieved outbound message confirms Thursday.',
        provenance: [{ sourceType: 'email' as const, sourceId: 'reply-1',
          conversationId: 'conv-1', timestamp: '2026-09-08T12:00:00Z',
          label: 'Professor Li', direction: 'outbound' as const,
          excerpt: '<script>bad()</script> Thursday works.' }],
      })),
    }
    const { container, unmount } = render(<AssistantView {...props} />)
    submitQuery(container, 'Did I reply to Professor Li?')
    await act(async () => {})
    expect(container.textContent).toContain('The retrieved outbound message confirms Thursday.')
    const sources = container.querySelector('details.assistant-sources')
    expect(sources?.textContent).toContain('Sources (1)')
    expect(sources?.textContent).toContain('reply-1')
    expect(sources?.textContent).toContain('conv-1')
    expect(sources?.textContent).toContain('outbound')
    expect(sources?.textContent).toContain('<script>bad()</script>')
    expect(container.querySelector('script')).toBeNull()
    submitQuery(container, 'What did I say?')
    await act(async () => {})
    expect(props.queryAssistant).toHaveBeenLastCalledWith({ query: 'What did I say?',
      previous_queries: ['Did I reply to Professor Li?'] })
    expect(container.querySelector('[aria-label="Visible state panel"]')).not.toBeNull()
    unmount()
  })

  it('shows bounded API error information alongside an honest answer', async () => {
    const props = { ...baseProps(), queryAssistant: vi.fn(async () => ({
      matches: [], kind: 'no-match' as const, mode: 'agent' as const,
      summary: 'I could not retrieve enough evidence.',
      error: { code: 'incomplete_retrieval', message: 'Some evidence could not be retrieved.' },
    })) }
    const { container, unmount } = render(<AssistantView {...props} />)
    submitQuery(container, 'Explain the missing reply')
    await act(async () => {})
    expect(container.querySelector('[role="status"]')?.textContent).toContain('Some evidence')
    expect(container.textContent).toContain('I could not retrieve enough evidence.')
    unmount()
  })

  it('mock chips work without a backend and plain text is only literal search', () => {
    const { container, unmount } = render(<AssistantView {...baseProps()} />)
    click(container.querySelectorAll('.assistant-chip-button')[1])
    expect(container.textContent).toContain('Mock data · local search')
    expect(container.querySelector('.assistant-answer')?.textContent).toContain('you are waiting on 1')
    expect(answerQuery(fixtures, 'What am I waiting on?').matches).toEqual([])
    expect(answerQuery(fixtures, '/search lease').matches[0].id).toBe('a-needs')
    expect(answerQuery(fixtures, '/update').summary).toContain('Supported commands:')
    unmount()
  })

  it('uses the explicit retrieval seam when one is provided', async () => {
    const props = {
      ...baseProps(),
      queryAssistant: vi.fn(async () => ({
        matches: [fixtures[1]],
        summary: 'Found one waiting Action.',
        kind: 'waiting' as const,
        operation: 'list_actions' as const,
      })),
    }
    const { container, unmount } = render(<AssistantView {...props} />)
    submitQuery(container, 'What am I waiting on?')
    await act(async () => {})
    expect(props.queryAssistant).toHaveBeenCalledWith({
      query: 'What am I waiting on?',
    })
    expect(container.textContent).toContain('Found one waiting Action.')
    unmount()
  })

  it('maps suggestion chips to deterministic slash commands', async () => {
    const props = {
      ...baseProps(),
      queryAssistant: vi.fn(async () => ({
        matches: [],
        summary: 'No waiting Actions.',
        kind: 'waiting' as const,
        operation: 'list_actions' as const,
      })),
    }
    const { container, unmount } = render(<AssistantView {...props} />)
    const chips = [...container.querySelectorAll('.assistant-chip-button')]
    for (const [index, command] of ['/today', '/waiting', '/due'].entries()) {
      click(chips[index])
      await act(async () => {})
      expect(props.queryAssistant).toHaveBeenLastCalledWith({ query: command })
    }
    unmount()
  })

  it('shows a safe retrieval error when the backend seam fails', async () => {
    const props = {
      ...baseProps(),
      queryAssistant: vi.fn(async () => {
        throw new Error('API 503 unavailable')
      }),
    }
    const { container, unmount } = render(<AssistantView {...props} />)
    submitQuery(container, 'maintenance')
    await act(async () => {})
    expect(container.querySelector('[role="alert"]')?.textContent).toContain('API 503 unavailable')
    expect(container.textContent).not.toContain('SQLite')
    unmount()
  })

  it('asks and renders an answer with compact clickable cards stating basis', () => {
    const props = baseProps()
    const { container, unmount } = render(<AssistantView {...props} />)
    submitQuery(container, '/waiting')

    const answers = [...container.querySelectorAll('.assistant-answer')]
    expect(answers.length).toBe(1)
    expect(answers[0].textContent).toContain('Based on 5 tracked Actions')

    const cards = [...container.querySelectorAll('.assistant-card')]
    expect(cards.length).toBe(1)
    expect(cards[0].textContent).toContain('Await visa appointment confirmation')
    click(cards[0])
    expect(props.onSelect).toHaveBeenCalledWith('a-waiting')
    unmount()
  })

  it('renders no-match message when nothing found', () => {
    const props = baseProps()
    const { container, unmount } = render(<AssistantView {...props} />)
    submitQuery(container, 'zzz-nothing-matches')
    expect(container.textContent).toContain('No matching Actions found.')
    unmount()
  })
})

describe('AssistantView side panel', () => {
  it('shows counts derived from the same actions prop', () => {
    const { container, unmount } = render(<AssistantView {...baseProps()} />)
    const headings = [...container.querySelectorAll('.assistant-panel-section h3')].map(
      (h) => h.textContent ?? '',
    )
    expect(headings[0]).toContain('Needs You (4)')
    expect(headings[1]).toContain('Waiting (1)')
    // Upcoming is top-3 by deadline among active actions with deadlines;
    // the 90-day 'Plan annual insurance review' action is the one excluded.
    const upcomingItems = container.querySelectorAll('.assistant-panel-section')[2]
    expect(upcomingItems.textContent).toContain('Sign the lease renewal')
    expect(upcomingItems.textContent).not.toContain('Plan annual insurance review')
    unmount()
  })

  it('opens detail card from panel item via onSelect', () => {
    const props = baseProps()
    const { container, unmount } = render(<AssistantView {...props} />)
    const panelItem = [...container.querySelectorAll('.assistant-panel-item')].find((el) =>
      el.textContent?.includes('Await visa appointment confirmation'),
    )
    expect(panelItem).toBeDefined()
    click(panelItem as Element)
    expect(props.onSelect).toHaveBeenCalledWith('a-waiting')
    unmount()
  })
})

describe('AssistantView embedded detail card', () => {
  function renderSelected() {
    const props = baseProps()
    const element = (
      <AssistantView
        {...props}
        selectedId="a-needs"
        actions={[
          makeAction({
            id: 'a-needs',
            goal: 'Sign the lease renewal',
            deadline: todayPlus(2),
            rationale: 'Landlord requires a signature.',
            lifecycleHistory: [
              {
                eventType: 'created',
                occurredAt: '2026-08-19T10:00:00Z',
                origin: 'user',
                resultingState: 'needs_user_action',
                evidenceCount: 1,
              },
            ],
          }),
        ]}
      />
    )
    return { props, ...render(element) }
  }

  it('renders interpretation vs source blocks and lifecycle history', () => {
    const { container, unmount } = renderSelected()
    const detail = container.querySelector('.assistant-detail')
    expect(detail).not.toBeNull()
    expect(detail?.querySelector('.assistant-interpretation')?.textContent).toContain('Landlord requires a signature.')
    expect(detail?.querySelector('.assistant-interpretation')?.textContent).toContain('Resolved when:')
    const quote = detail?.querySelector('.assistant-quote')
    expect(quote?.textContent).toContain('Acme HR')
    expect(quote?.textContent).toContain('Please confirm your benefits selection.')
    expect(detail?.querySelector('.assistant-history')?.textContent).toContain('created')
    unmount()
  })

  it('invokes onComplete and onCancel with selected id', () => {
    const { props, container, unmount } = renderSelected()
    const buttons = [...container.querySelectorAll('.assistant-actions-row button')]
    click(buttons.find((b) => b.textContent === 'Complete') as Element)
    click(buttons.find((b) => b.textContent === 'Cancel') as Element)
    expect(props.onComplete).toHaveBeenCalledWith('a-needs')
    expect(props.onCancel).toHaveBeenCalledWith('a-needs')
    unmount()
  })
})

describe('AssistantView honest states', () => {
  it('disables input while loading', () => {
    const props = baseProps()
    const { container, unmount } = render(<AssistantView {...props} loading={true} />)
    expect(inputOf(container).disabled).toBe(true)
    expect([...container.querySelectorAll('.assistant-chip-button')].every((b) => (b as HTMLButtonElement).disabled)).toBe(true)
    unmount()
  })

  it('shows error with Retry calling onRetry', () => {
    const props = baseProps()
    const { container, unmount } = render(<AssistantView {...props} error="Could not load Actions." />)
    const alert = container.querySelector('.assistant-error')
    expect(alert?.textContent).toContain('Could not load Actions.')
    click(container.querySelector('.assistant-retry') as Element)
    expect(props.onRetry).toHaveBeenCalledTimes(1)
    unmount()
  })

  it('shows empty state copy when no actions', () => {
    const props = { ...baseProps(), actions: [] }
    const { container, unmount } = render(<AssistantView {...props} />)
    expect(container.querySelector('.assistant-empty')?.textContent).toMatch(/No tracked Actions yet/)
    unmount()
  })

  it('intro message is honest: mentions search/tracked Actions, no AI persona magic claims', () => {
    const { container, unmount } = render(<AssistantView {...baseProps()} />)
    const intro = container.querySelector('.assistant-message.assistant-system .assistant-text')
    expect(intro?.textContent).toContain('search and summarize your tracked Actions')
    expect(container.textContent).not.toMatch(/\bAI\b/)
    expect(container.textContent.toLowerCase()).not.toContain('intelligent')
    expect(container.textContent.toLowerCase()).not.toContain('typing')
    unmount()
  })
})
