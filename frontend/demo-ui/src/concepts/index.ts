/**
 * Shared 4-concept foundation.
 *
 * Every concept renders over the same ActionDataSource and ActionView contract;
 * the switcher is pure local state (no router) so each concept slot stays a
 * drop-in replacement target for its dedicated implementation.
 */

export type ConceptKey = 'inbox' | 'focus' | 'assistant' | 'flow'

/** Internal-only slot for the pre-existing board/detail view. Not part of the
 *  four-concept comparison; kept reachable for regression safety. */
export type LegacyViewKey = 'legacy-board'

export interface ConceptMeta {
  key: ConceptKey
  label: string
  tagline: string
}

/** Ordered concept metadata — the single source of truth for the switcher. */
export const CONCEPTS: ConceptMeta[] = [
  { key: 'inbox', label: 'Inbox', tagline: 'Triage incoming Actions' },
  { key: 'focus', label: 'Focus', tagline: 'What needs you now' },
  { key: 'assistant', label: 'Assistant', tagline: 'Guided next steps' },
  { key: 'flow', label: 'Flow', tagline: 'Waiting and momentum' },
]
