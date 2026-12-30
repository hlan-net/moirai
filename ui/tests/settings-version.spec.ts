import { test, expect } from '@playwright/test'

test.use({
  httpCredentials: {
    username: process.env.ADMIN_USERNAME || 'testuser',
    password: process.env.ADMIN_PASSWORD || 'testpassword',
  },
})

test.describe('Settings Page Version Display', () => {
  test('version information should load and display correctly', async ({ page }) => {
    // Navigate to root to ensure we are logged in (via httpCredentials)
    await page.goto('/')
    await page.waitForLoadState('networkidle')

    // Navigate to settings page
    await page.goto('/#/settings')

    // The versions are on the About tab
    await page.getByRole('button', { name: 'About', exact: true }).click()
    await expect(page.getByRole('heading', { name: 'About Moirai' })).toBeVisible()

    const aboutSection = page.getByRole('heading', { name: 'About Moirai' }).locator('..')

    const uiRow = aboutSection.getByText('UI', { exact: true }).locator('..')
    await expect(uiRow).toBeVisible()
    await expect(uiRow.locator('.version-value')).toContainText('Moirai UI v')

    const apiRow = aboutSection.getByText('API', { exact: true }).locator('..')
    await expect(apiRow).toBeVisible()
    await expect(apiRow.locator('.version-value')).toContainText('Moirai v')
  })

  test('the copied details name the address of the deployment', async ({ page }) => {
    await page.addInitScript(() => {
      Object.defineProperty(navigator, 'clipboard', {
        configurable: true,
        value: {
          writeText: async (text: string) => {
            ;(window as unknown as { copiedAbout: string }).copiedAbout = text
          },
        },
      })
    })
    // Needs no backend: the copied text is made in the page.
    await page.addInitScript(() => window.localStorage.setItem('token', 'test-token'))
    await page.route('**/api/**', async (route) => {
      if (new URL(route.request().url()).pathname === '/api/auth/me') {
        return route.fulfill({ json: { id: 'u1', email: 'admin@localhost.local', role: 'admin' } })
      }
      return route.fulfill({ json: [] })
    })
    await page.goto('/#/settings')
    await page.getByRole('button', { name: 'About', exact: true }).click()
    await page.getByRole('button', { name: 'Copy details' }).click()
    await expect(page.getByText('Copied')).toBeVisible()

    const copied = await page.evaluate(
      () => (window as unknown as { copiedAbout: string }).copiedAbout
    )
    const lines = copied.split('\n')
    expect(lines[0]).toBe('About Moirai')
    expect(lines[1]).toBe(new URL(page.url()).origin)
    expect(lines[2]).toBe('UI')
  })
})
