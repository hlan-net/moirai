// GitHub sends the browser back to the callback URL of the OAuth app,
// `/login?code=...&state=...`, or `/login?error=...` when the user said no:
// a path, not a route of this app, whose routes live in the hash. Loaded as
// it is, the hash is empty, the Stream page opens, nobody exchanges the code
// and a refusal is not shown. So a load of the callback path is moved to the
// Login route before the app starts, with what GitHub answered in the
// route's query (#453).

export interface ReturnLocation {
  pathname: string
  search: string
}

export const OAUTH_CALLBACK_PATH = '/login'

const STATE_KEY = 'moirai_oauth_state'

/** Where to send the browser when it was loaded on the callback path, else null. */
export const loginRouteForOAuthReturn = (location: ReturnLocation): string | null => {
  if (location.pathname.replace(/\/+$/, '') !== OAUTH_CALLBACK_PATH) return null
  const params = new URLSearchParams(location.search)
  const query = new URLSearchParams()
  // Only what the Login route reads; anything else in the address is dropped.
  for (const name of ['code', 'state', 'error']) {
    const value = params.get(name)
    if (value) query.set(name, value)
  }
  const answer = query.toString()
  return answer ? `/#/login?${answer}` : '/#/login'
}

// The state ties a return to the browser that left for GitHub. Without it,
// a link carrying somebody else's unused code would sign this browser in to
// their account (login CSRF). It lives in the session storage of the tab
// that started the sign-in and is good for one return.

/** A new state for a sign-in that is about to leave for GitHub. */
export const startOAuthState = (): string => {
  const bytes = new Uint8Array(24)
  crypto.getRandomValues(bytes)
  const state = Array.from(bytes, (byte) => byte.toString(16).padStart(2, '0')).join('')
  sessionStorage.setItem(STATE_KEY, state)
  return state
}

/** Is this the state this tab left with? Asking uses it up. */
export const takeOAuthState = (returned: string): boolean => {
  const expected = sessionStorage.getItem(STATE_KEY)
  sessionStorage.removeItem(STATE_KEY)
  return !!expected && !!returned && returned === expected
}
