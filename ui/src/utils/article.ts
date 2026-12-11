// An article as the Stream page shows it, parsed from /api/stream.rss.

export interface IssueRef {
  kind: 'event' | 'trend'
  name: string
  id?: string
  // An Event that the event grouping made from several publishers' articles
  // (#378), how many publishers report it, and in how many languages (#469).
  automatic?: boolean
  sources?: number
  languages?: number
}

// The mark of an Event of the event grouping (EVENT_GROUP_ORIGIN in the API).
export const EVENT_GROUP_ORIGIN = 'event_group'

// The automatic Event that an article's flag shows: the one most publishers
// report, or undefined when the article has none.
export const flaggedEvent = (article: Article): IssueRef | undefined =>
  (article.issueRefs || [])
    .filter((ref) => ref.kind === 'event' && ref.automatic && ref.sources)
    .reduce<IssueRef | undefined>(
      (most, ref) => (most && (most.sources as number) >= (ref.sources as number) ? most : ref),
      undefined
    )

// The number of publishers on an article's flag, or undefined without one.
export const eventSources = (article: Article): number | undefined => flaggedEvent(article)?.sources

// The number of languages the flagged Event is reported in, when more than
// one: the flag then gets a ring (#469).
export const eventLanguages = (article: Article): number | undefined => {
  const languages = flaggedEvent(article)?.languages
  return languages && languages > 1 ? languages : undefined
}

// The text that says an Event was grouped automatically.
export const automaticNote = (sources?: number, languages?: number): string => {
  const parts = []
  if (sources) parts.push(`${sources} sources`)
  if (languages && languages > 1) parts.push(`${languages} languages`)
  return parts.length ? `${parts.join(' · ')} · grouped automatically` : 'Grouped automatically'
}

// The events and trends of an article, by kind, as the popover lists them.
export const refsOfKind = (article: Article, kind: IssueRef['kind']): IssueRef[] => {
  const refs = (article.issueRefs || []).filter((ref) => ref.kind === kind)
  if (refs.length) return refs
  const names = (kind === 'event' ? article.events : article.trends) || []
  return names.map((name) => ({ kind, name }))
}

export interface Article {
  _id: string
  // The article's document id, when the feed carries it (#379).
  docId?: string
  title: string
  summary: string
  link: string
  published: string
  feed_url: string
  issues?: {
    id: string
    title: string
    kind: string
    status: string
    origin?: string | null
    sources?: number | null
    languages?: number | null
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
