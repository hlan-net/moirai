// GitHub sends the browser back to the callback URL of the OAuth app,
// `/login?code=...&state=...`: a path, not a route of this app, whose routes
// live in the hash. Loaded as it is, the hash is empty, the Stream page opens
// and nobody exchanges the code. So the return is moved to the Login route
// before the app starts, with the code and the state in the route's query
// (#453).

export interface ReturnLocation {
  pathname: string
  search: string
}

export const OAUTH_CALLBACK_PATH = '/login'

const STATE_KEY = 'moirai_oauth_state'

/** Where to send the browser when it has just come back from GitHub, else null. */
export const loginRouteForOAuthReturn = (location: ReturnLocation): string | null => {
  if (location.pathname.replace(/\/+$/, '') !== OAUTH_CALLBACK_PATH) return null
  const params = new URLSearchParams(location.search)
  const code = params.get('code')
  if (!code) return null
  const query = new URLSearchParams({ code, state: params.get('state') ?? '' })
  return `/#/login?${query.toString()}`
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
