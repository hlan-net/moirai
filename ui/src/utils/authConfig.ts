// The public auth config (GET /api/auth/config), fetched once per page load
// for what the UI offers beyond signing in: today whether an article, an Event
// or a Trend can be shared to Bluesky (#379, #474). A failed fetch is not kept, so the next ask retries.

export interface PublicAuthConfig {
  bluesky_enabled?: boolean
}

let pending: Promise<PublicAuthConfig> | null = null

export const loadAuthConfig = (): Promise<PublicAuthConfig> => {
  if (!pending) {
    pending = fetch('/api/auth/config')
      .then((response) => {
        if (!response.ok) throw new Error(`auth config: ${response.status}`)
        return response.json()
      })
      .catch(() => {
        pending = null
        return {}
      })
  }
  return pending
}
