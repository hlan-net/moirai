// An article as the Stream page shows it, parsed from /api/stream.rss.

export interface IssueRef {
  kind: 'event' | 'trend'
  name: string
  id?: string
  // An Event that the event grouping made from several publishers' articles
  // (#378), and how many publishers report it.
  automatic?: boolean
  sources?: number
}

// The mark of an Event of the event grouping (EVENT_GROUP_ORIGIN in the API).
export const EVENT_GROUP_ORIGIN = 'event_group'

// The number of publishers on an article's flag: the largest of its
// automatic Events, or undefined when it has none.
export const eventSources = (article: Article): number | undefined => {
  const counts = (article.issueRefs || [])
    .filter((ref) => ref.kind === 'event' && ref.automatic && ref.sources)
    .map((ref) => ref.sources as number)
  return counts.length ? Math.max(...counts) : undefined
}

// The text that says an Event was grouped automatically.
export const automaticNote = (sources?: number): string =>
  sources ? `${sources} sources · grouped automatically` : 'Grouped automatically'

// The events and trends of an article, by kind, as the popover lists them.
export const refsOfKind = (article: Article, kind: IssueRef['kind']): IssueRef[] => {
  const refs = (article.issueRefs || []).filter((ref) => ref.kind === kind)
  if (refs.length) return refs
  const names = (kind === 'event' ? article.events : article.trends) || []
  return names.map((name) => ({ kind, name }))
}

export interface Article {
  _id: string
  title: string
  summary: string
  link: string
  published: string
  feed_url: string
  issues?: {
    id: string
    logos: string
    longevity: string
    status: string
    origin?: string | null
    sources?: number | null
  }[]
  events?: string[]
  // The events and trends with their issue ids, when the feed carries them (#376).
  issueRefs?: IssueRef[]
  trends?: string[]
  annotations?: {
    topics: string[]
    priority: 'low' | 'medium' | 'high'
    sentiment: 'positive' | 'neutral' | 'negative'
  }
  feed_title?: string
  feed_favicon?: string
  /** Stream section (#266): main | sports | culture | business */
  section?: string
  cached_at?: string
}
