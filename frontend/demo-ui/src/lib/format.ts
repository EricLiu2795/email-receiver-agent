/**
 * Presentation helpers. All values are derived from the ActionView contract —
 * the data source never learns about formatting.
 */

/** "in 2 days" / "today" / "in 1 day" from an ISO date (yyyy-mm-dd). */
export function formatDeadline(isoDate: string): string {
  const target = new Date(isoDate + 'T00:00:00')
  const today = new Date()
  today.setHours(0, 0, 0, 0)
  const days = Math.round((target.getTime() - today.getTime()) / 86_400_000)
  if (days <= 0) return days === 0 ? 'today' : 'overdue'
  return days === 1 ? 'in 1 day' : 'in ' + days + ' days'
}

/** True when the deadline falls within the attention window (default 3 days). */
export function isApproaching(isoDate: string, windowDays = 3): boolean {
  const target = new Date(isoDate + 'T00:00:00').getTime()
  const now = Date.now()
  return target - now >= 0 && target - now <= windowDays * 86_400_000
}

/** "2 days" / "5 days" / "1 day" from an ISO-8601 datetime. */
export function formatWaitingSince(iso: string): string {
  const then = new Date(iso).getTime()
  const days = Math.max(1, Math.round((Date.now() - then) / 86_400_000))
  return days === 1 ? '1 day' : days + ' days'
}

/** Short human timestamp, e.g. "Feb 3, 09:41". */
export function formatTimestamp(iso: string): string {
  return new Date(iso).toLocaleString(undefined, {
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  })
}

/** Relative day label, e.g. "Today", "Yesterday", "3 days ago". */
export function relativeDay(iso: string): string {
  const then = new Date(iso)
  const now = new Date()
  const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime()
  const startOfDay = new Date(then.getFullYear(), then.getMonth(), then.getDate()).getTime()
  const days = Math.round((startOfToday - startOfDay) / 86_400_000)
  if (days === 0) return 'Today'
  if (days === 1) return 'Yesterday'
  return days + ' days ago'
}
