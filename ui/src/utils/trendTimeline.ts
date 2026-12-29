// A trend's events in time, as the Stream page's side column lists them (#393).

// The mark of a Trend of the trend linking (TREND_LINK_ORIGIN in the API).
export const TREND_LINK_ORIGIN = 'trend_link'

// An issue another holds, from GET /api/issues/<id>?expand=issues. An Event
// of the event grouping says when it was reported and by whom; one that no
// longer exists is listed as the trend remembers it, marked `gone`.
export interface NestedIssue {
  id: string
  title?: string
  kind?: string
  article_links: string[]
  first_published?: string | null
  last_published?: string | null
  sources?: number | null
  languages?: number | null
  archived?: boolean
  gone?: boolean
}

export interface TimelineEntry {
  id: string
  title: string
  // The day, or the days, it was reported on, and the first of them for <time>.
  when: string
  datetime?: string
  note: string
  gone: boolean
}

const dateOf = (value?: string | null): Date | null => {
  if (!value) return null
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? null : date
}

const dayText = (date: Date, withYear: boolean): string =>
  date.toLocaleDateString(undefined, {
    day: 'numeric',
    month: 'short',
    ...(withYear ? { year: 'numeric' } : {}),
  })

const sameDay = (a: Date, b: Date): boolean => a.toDateString() === b.toDateString()

// A year is said only when it is not this one.
const outsideThisYear = (date: Date): boolean => date.getFullYear() !== new Date().getFullYear()

const noteOf = (child: NestedIssue): string => {
  if (child.gone) return 'No longer kept'
  const parts = []
  if (child.sources) parts.push(`${child.sources} source${child.sources === 1 ? '' : 's'}`)
  if (child.languages && child.languages > 1) parts.push(`${child.languages} languages`)
  if (child.archived) parts.push('articles expired')
  return parts.join(' · ')
}

// What an event is sorted by: one without a time comes after every other.
const timeOf = (date: Date | null): number => date?.getTime() ?? Number.MIN_SAFE_INTEGER

// The events newest first, as the stream is; one without a time last. Empty
// when none of them has a time: there is then no timeline to draw.
export const timelineOf = (children: NestedIssue[]): TimelineEntry[] => {
  const dated = children.map((child) => ({ child, first: dateOf(child.first_published) }))
  if (!dated.some((entry) => entry.first)) return []
  // A copy is sorted: the build's library has no toSorted().
  return [...dated]
    .sort((a, b) => timeOf(b.first) - timeOf(a.first))
    .map(({ child, first }) => ({
      id: child.id,
      title: child.title || 'Untitled',
      when: first ? dayText(first, outsideThisYear(first)) : '',
      datetime: first?.toISOString(),
      note: noteOf(child),
      gone: !!child.gone,
    }))
}

// From the first report of the events to the last, e.g. "1 Dec – 29 Dec".
export const spanText = (children: NestedIssue[]): string => {
  const times = children
    .flatMap((child) => [dateOf(child.first_published), dateOf(child.last_published)])
    .filter((date): date is Date => date !== null)
    .sort((a, b) => a.getTime() - b.getTime())
  const first = times.at(0)
  const last = times.at(-1)
  if (!first || !last) return ''
  const withYear = outsideThisYear(first) || outsideThisYear(last)
  if (sameDay(first, last)) return dayText(first, withYear)
  return `${dayText(first, withYear)} – ${dayText(last, withYear)}`
}
