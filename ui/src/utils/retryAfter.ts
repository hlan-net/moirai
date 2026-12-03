// The wait a 429 or 503 answer asks for, from its Retry-After header: a
// number of seconds or an HTTP date. Null when the header is missing or
// cannot be read.
export const retryAfterMs = (header: string | null, now = Date.now()): number | null => {
  if (!header) return null
  const value = header.trim()
  if (/^\d+$/.test(value)) return Number(value) * 1000
  const date = Date.parse(value)
  if (Number.isNaN(date)) return null
  return Math.max(0, date - now)
}
