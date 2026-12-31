// What the Stream page's side column is open on (#376): an article of the
// stream, or an issue (an event or a trend). The subject lives in the page's
// `open` query parameter, so Back closes the column and a view can be shared.

export type SubjectRef = { type: 'article'; link: string } | { type: 'issue'; id: string }

const ARTICLE_PREFIX = 'article:'
const ISSUE_PREFIX = 'issue:'

/** Reads the `open` query value; null for anything that is not a subject. */
export const parseSubject = (value: unknown): SubjectRef | null => {
  if (typeof value !== 'string') return null
  if (value.startsWith(ARTICLE_PREFIX)) {
    const link = value.slice(ARTICLE_PREFIX.length)
    return link ? { type: 'article', link } : null
  }
  if (value.startsWith(ISSUE_PREFIX)) {
    const id = value.slice(ISSUE_PREFIX.length)
    // Issue ids go into a request path; keep to the characters the API accepts.
    return /^[A-Za-z0-9_-]+$/.test(id) ? { type: 'issue', id } : null
  }
  return null
}

export const formatSubject = (subject: SubjectRef): string =>
  subject.type === 'article' ? `${ARTICLE_PREFIX}${subject.link}` : `${ISSUE_PREFIX}${subject.id}`

export const sameSubject = (a: SubjectRef | null, b: SubjectRef | null): boolean =>
  (a === null && b === null) || (a !== null && b !== null && formatSubject(a) === formatSubject(b))

// More columns than a reader opens by hand. An address is something anyone
// can write: without a limit, one naming hundreds of subjects would make as
// many columns, each with its own requests.
export const MAX_OPEN_SUBJECTS = 12

/**
 * Reads every `open` query value: the address names one subject, or several
 * when conversations are open beside each other. Each subject once, in order,
 * and no more than the limit: of more, those named last are kept, so that a
 * subject opened past the limit takes the place of the one opened first.
 */
export const parseSubjects = (value: unknown): SubjectRef[] => {
  const subjects: SubjectRef[] = []
  for (const one of Array.isArray(value) ? value : [value]) {
    const subject = parseSubject(one)
    if (subject && !subjects.some((other) => sameSubject(other, subject))) subjects.push(subject)
  }
  return subjects.slice(-MAX_OPEN_SUBJECTS)
}
