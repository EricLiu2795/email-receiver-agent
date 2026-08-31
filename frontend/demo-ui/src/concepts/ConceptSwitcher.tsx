import { CONCEPTS, type ConceptKey } from './index'

interface Props {
  active: ConceptKey | null
  onSelect: (key: ConceptKey) => void
}

/** Top-level concept tabs: Inbox | Focus | Assistant | Flow. */
export function ConceptSwitcher({ active, onSelect }: Props) {
  return (
    <nav className="concept-switcher" role="tablist" aria-label="Concepts">
      {CONCEPTS.map((concept) => (
        <button
          key={concept.key}
          type="button"
          role="tab"
          aria-selected={concept.key === active}
          className={concept.key === active ? 'concept-tab active' : 'concept-tab'}
          onClick={() => onSelect(concept.key)}
        >
          {concept.label}
        </button>
      ))}
    </nav>
  )
}
