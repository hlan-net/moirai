// The health of a feed in the feed list (#416): when it last brought an
// article, when a fetch last succeeded, and whether it needs a look.

export interface FeedHealthFields {
  added_at?: string
  // null: no article stored from the feed within the time articles are kept.
  last_article_at?: string | null
  last_success_at?: string
  last_fetch_at?: string
  last_fetch_error?: string
  last_fetch_problem?: string
}

export const SILENT_DAYS = 30
const DAY_MS = 24 * 60 * 60 * 1000

const time = (value?: string | null): number | null => {
  if (!value) return null
  const ms = Date.parse(value)
  return Number.isNaN(ms) ? null : ms
}

/** "5 min ago", "3 h ago", "12 d ago"; "never" without a time. */
export const ago = (value: string | null | undefined, now = Date.now()): string => {
  const ms = time(value)
  if (ms === null) return 'never'
  const minutes = Math.max(0, Math.round((now - ms) / 60000))
  if (minutes < 60) return `${minutes} min ago`
  const hours = Math.round(minutes / 60)
  if (hours < 48) return `${hours} h ago`
  return `${Math.round(hours / 24)} d ago`
}

/** No article for 30 days or more. A feed without a stored article counts from when
 * it was added, so a new feed is not silent before it has had the time. */
export const isSilent = (feed: FeedHealthFields, now = Date.now()): boolean => {
  const since = time(feed.last_article_at) ?? time(feed.added_at)
  return since !== null && now - since >= SILENT_DAYS * DAY_MS
}

/** When a fetch last succeeded. A feed fetched before #416 has no
 * last_success_at yet; its last_fetch_at was a success when no error is
 * recorded with it. */
export const lastSuccess = (feed: FeedHealthFields): string | undefined =>
  feed.last_success_at ?? (feed.last_fetch_error ? undefined : feed.last_fetch_at)

/** What is wrong with the last fetch, in words, or null. */
export const fetchProblem = (feed: FeedHealthFields): string | null => {
  if (feed.last_fetch_error) return `Last fetch failed: ${feed.last_fetch_error}`
  if (feed.last_fetch_problem === 'unparseable') return 'Last fetch was not a feed'
  if (feed.last_fetch_problem === 'no_entries') return 'Last fetch had no entries'
  return null
}

/** For sorting: oldest last article first, feeds that never brought one before them. */
export const byLastArticle = (a: FeedHealthFields, b: FeedHealthFields): number =>
  (time(a.last_article_at) ?? -Infinity) - (time(b.last_article_at) ?? -Infinity)
