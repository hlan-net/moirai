import { test, expect } from '@playwright/test'

// Settings holds the GitHub OAuth client, the one sign-in provider besides
// the password (#453). The Google and Entra fields are gone.

test.use({
  httpCredentials: {
    username: process.env.ADMIN_USERNAME || 'testuser',
    password: process.env.ADMIN_PASSWORD || 'testpassword',
  },
})

test('the admin sets the GitHub client, and no Google or Entra one', async ({ page }) => {
  // The saves are caught here, so the stack's settings stay as they are.
  let saved: Record<string, unknown> | null = null
  await page.route('**/api/config', async (route) => {
    if (route.request().method() !== 'PUT') return route.continue()
    saved = route.request().postDataJSON()
    return route.fulfill({ json: { message: 'Config updated' } })
  })
  await page.route('**/api/auth/me/settings', async (route) => {
    if (route.request().method() !== 'PUT') return route.continue()
    return route.fulfill({ json: { message: 'Settings updated' } })
  })

  await page.goto('/')
  await page.waitForLoadState('networkidle')
  await page.goto('/#/settings')
  await page.getByRole('button', { name: 'System Settings' }).click()
  await page.getByRole('button', { name: /Authentication Provider Configuration/ }).click()

  await expect(page.getByLabel('GitHub Client ID:')).toBeVisible()
  await expect(page.getByLabel('GitHub Client Secret:')).toHaveAttribute('type', 'password')
  await expect(page.getByLabel(/Google/)).toHaveCount(0)
  await expect(page.getByLabel(/Entra/)).toHaveCount(0)

  await page.getByLabel('GitHub Client ID:').fill('gh-client')
  await page.getByLabel('GitHub Client Secret:').fill('gh-secret')
  await page.getByRole('button', { name: 'Save All Settings' }).click()

  await expect.poll(() => saved).not.toBeNull()
  expect(saved).toMatchObject({ github_client_id: 'gh-client', github_client_secret: 'gh-secret' })
  expect(saved).not.toHaveProperty('google_client_id')
  expect(saved).not.toHaveProperty('entra_client_id')
  expect(saved).not.toHaveProperty('entra_tenant_id')
})
