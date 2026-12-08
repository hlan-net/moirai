import type { Page, Route } from '@playwright/test'

// The API as the sign-in page meets it without a session: the public auth
// config, a 401 for the user, and an empty answer for the rest. A test adds
// what it needs with `extra`, which answers a route or leaves it (false).

export const mockSignInApi = async (
  page: Page,
  authConfig: Record<string, unknown>,
  extra?: (url: URL, route: Route) => Promise<boolean>
) => {
  await page.route('**/api/**', async (route) => {
    const url = new URL(route.request().url())
    if (extra && (await extra(url, route))) return
    if (url.pathname === '/api/auth/config') {
      return route.fulfill({ json: authConfig })
    }
    if (url.pathname === '/api/auth/me') {
      return route.fulfill({ status: 401, json: { message: 'Unauthorized' } })
    }
    return route.fulfill({ json: [] })
  })
}
