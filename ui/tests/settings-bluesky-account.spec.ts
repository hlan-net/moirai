import { test, expect, type Page, type Route } from '@playwright/test'

// Settings > System shows an admin the deployment's Bluesky account and tests
// its sign-in (#483). The account is in the Secret only; the API is mocked
// here, so Bluesky is never contacted.

const HANDLE = 'moirai.bsky.social'
const ACCOUNT = {
  status: 'ok',
  handle: HANDLE,
  display_name: 'Moirai Press Review',
  avatar: null,
  did: 'did:plc:abc123',
}

const openBluesky = async (
  page: Page,
  options: { handle: string; role?: string; test?: (route: Route) => Promise<void> }
) => {
  await page.addInitScript(() => window.localStorage.setItem('token', 'test-token'))
  await page.route('**/api/**', async (route) => {
    const url = new URL(route.request().url())
    if (url.pathname === '/api/auth/me') {
      return route.fulfill({
        json: { id: 'u1', email: 'admin@localhost.local', role: options.role ?? 'admin' },
      })
    }
    if (url.pathname === '/api/auth/config') {
      return route.fulfill({
        json: { github_client_id: '', allow_registration: false, bluesky_handle: options.handle },
      })
    }
    if (url.pathname === '/api/bluesky/account/test' && options.test) {
      return options.test(route)
    }
    if (url.pathname === '/api/config' || url.pathname === '/api/llm/catalog') {
      return route.fulfill({ json: {} })
    }
    return route.fulfill({ json: [] })
  })
  await page.goto('/#/settings')
  await page.getByRole('button', { name: 'System', exact: true }).click()
}

const section = (page: Page) => page.getByTestId('bluesky-account')

test('without credentials the section says sharing is off and what turns it on', async ({
  page,
}) => {
  await openBluesky(page, { handle: '' })

  await expect(section(page).getByRole('heading', { name: 'Bluesky' })).toBeVisible()
  await expect(section(page).getByTestId('bluesky-off')).toContainText('BLUESKY_APP_PASSWORD')
  await expect(section(page).getByTestId('bluesky-off')).toContainText('bluesky.existingSecret')
  await expect(section(page).getByRole('button', { name: 'Test sign-in' })).toHaveCount(0)
})

test('the admin sees the handle and a test that names the account', async ({ page }) => {
  let release: () => void = () => {}
  const held = new Promise<void>((resolve) => (release = resolve))
  let method = ''
  await openBluesky(page, {
    handle: HANDLE,
    test: async (route) => {
      method = route.request().method()
      await held
      await route.fulfill({ json: ACCOUNT })
    },
  })

  await expect(section(page).getByTestId('bluesky-handle')).toHaveText(`@${HANDLE}`)
  await section(page).getByRole('button', { name: 'Test sign-in' }).click()
  await expect(section(page).getByRole('button', { name: 'Testing...' })).toBeDisabled()

  release()
  const card = section(page).getByTestId('bluesky-account-card')
  await expect(card).toContainText('Moirai Press Review')
  await expect(card).toContainText(`@${HANDLE}`)
  await expect(card).toContainText('did:plc:abc123')
  await expect(section(page).getByRole('button', { name: 'Test sign-in' })).toBeEnabled()
  expect(method).toBe('POST')
})

test('a failed sign-in shows the error', async ({ page }) => {
  await openBluesky(page, {
    handle: HANDLE,
    test: (route) =>
      route.fulfill({
        status: 502,
        json: { error: 'Bluesky sign-in failed: check the handle and the app password' },
      }),
  })

  await section(page).getByRole('button', { name: 'Test sign-in' }).click()
  await expect(section(page).getByTestId('bluesky-test-error')).toContainText(
    'Bluesky sign-in failed'
  )
  await expect(section(page).getByTestId('bluesky-account-card')).toHaveCount(0)
})

test('a user who is not an admin has no Bluesky section', async ({ page }) => {
  await openBluesky(page, { handle: HANDLE, role: 'user' })

  await expect(page.getByTestId('model-catalog')).toBeVisible()
  await expect(section(page)).toHaveCount(0)
})
