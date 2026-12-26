// The auth config (GET /api/auth/config) for what the UI offers beyond
// signing in: today the handle of the deployment's Bluesky account, which
// says whether an article, an Event or a Trend can be shared and under which
// account (#379, #474).
// The server names it to a signed-in caller only (#483), so the request
// carries the token, and the answer is kept for that token alone: what an
// anonymous reader was told is not what the same page shows after a sign-in.
// A failed fetch is not kept, so the next ask retries.
import { authFetch } from './authFetch'

export interface AuthConfig {
  bluesky_handle?: string
}

let pending: Promise<AuthConfig> | null = null
let pendingToken: string | null = null

export const loadAuthConfig = (): Promise<AuthConfig> => {
  const token = localStorage.getItem('token')
  if (!pending || pendingToken !== token) {
    const request: Promise<AuthConfig> = authFetch('/api/auth/config', { requireAuth: false })
      .then((response) => {
        if (!response.ok) throw new Error(`auth config: ${response.status}`)
        return response.json()
      })
      .catch(() => {
        if (pending === request) pending = null
        return {}
      })
    pending = request
    pendingToken = token
  }
  return pending
}
