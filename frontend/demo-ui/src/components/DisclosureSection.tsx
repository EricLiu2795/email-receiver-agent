import { useState, type ReactNode } from 'react'

interface Props {
  title: string
  defaultOpen?: boolean
  children: ReactNode
}

/** Minimal disclosure section (accordion). Default collapsed. */
export function DisclosureSection({ title, defaultOpen = false, children }: Props) {
  const [open, setOpen] = useState(defaultOpen)
  return (
    <section className="disclosure">
      <button
        type="button"
        className="disclosure-head"
        aria-expanded={open}
        onClick={() => setOpen((value) => !value)}
      >
        <span>{title}</span>
        <span className="disclosure-chevron" aria-hidden="true">{open ? '⌃' : '⌄'}</span>
      </button>
      {open && <div className="disclosure-body">{children}</div>}
    </section>
  )
}
