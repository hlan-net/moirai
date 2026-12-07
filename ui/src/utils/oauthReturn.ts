// GitHub sends the browser back to the callback URL of the OAuth app,
// `/login?code=...`: a path, not a route of this app, whose routes live in
// the hash. Loaded as it is, the hash is empty, the Stream page opens and
// nobody exchanges the code. So the return is moved to the Login route
// before the app starts, with the code in the route's query (#453).

export interface ReturnLocation {
  pathname: string
  search: string
}

export const OAUTH_CALLBACK_PATH = '/login'

/** Where to send the browser when it has just come back from GitHub, else null. */
export const loginRouteForOAuthReturn = (location: ReturnLocation): string | null => {
  if (location.pathname.replace(/\/+$/, '') !== OAUTH_CALLBACK_PATH) return null
  const code = new URLSearchParams(location.search).get('code')
  if (!code) return null
  return `/#/login?code=${encodeURIComponent(code)}`
}
