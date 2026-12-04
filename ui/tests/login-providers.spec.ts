import { test, expect, type Page } from '@playwright/test'

// Sign-in is by password and, when the deployment has a client id, GitHub
// (#453). The Google and Microsoft buttons, which only showed an alert, are
// gone, and a provider that is not configured shows no button.

const mockApi = async (page: Page, authConfig: Record<string, string>) => {
  await page.route('**/api/**', async (route) => {
    const url = new URL(route.request().url())
    if (url.pathname === '/api/auth/config') {
      return route.fulfill({ json: authConfig })
    }
    if (url.pathname === '/api/auth/me') {
      return route.fulfill({ status: 401, json: { message: 'Unauthorized' } })
    }
    return route.fulfill({ json: [] })
  })
}

test('without a GitHub client the sign-in page has the password form only', async ({ page }) => {
  await mockApi(page, { github_client_id: '' })
  await page.goto('/#/login')

  await expect(page.getByRole('button', { name: 'Sign In' })).toBeVisible()
  await expect(page.getByRole('button', { name: /GitHub/ })).toHaveCount(0)
  await expect(page.getByRole('button', { name: /Google/ })).toHaveCount(0)
  await expect(page.getByRole('button', { name: /Microsoft/ })).toHaveCount(0)
  await expect(page.getByText('OR', { exact: true })).toHaveCount(0)
})

test('with a GitHub client the sign-in page offers GitHub, and nothing else', async ({ page }) => {
  // Ids an earlier release may still have stored make no button.
  await mockApi(page, {
    github_client_id: 'gh-client',
    google_client_id: 'g-client',
    entra_client_id: 'e-client',
  })
  let dialogs = 0
  page.on('dialog', (dialog) => {
    dialogs += 1
    void dialog.dismiss()
  })
  await page.goto('/#/login')

  await expect(page.getByRole('button', { name: 'Sign in with GitHub' })).toBeVisible()
  await expect(page.getByRole('button', { name: /Google/ })).toHaveCount(0)
  await expect(page.getByRole('button', { name: /Microsoft/ })).toHaveCount(0)

  // The button leaves for GitHub with the client id; no alert on the way.
  await page.route('https://github.com/**', (route) =>
    route.fulfill({ status: 200, contentType: 'text/html', body: '<title>github</title>' })
  )
  await page.getByRole('button', { name: 'Sign in with GitHub' }).click()
  await page.waitForURL(/github\.com\/login\/oauth\/authorize\?client_id=gh-client/)
  expect(dialogs).toBe(0)
})
