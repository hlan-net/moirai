import { test, expect, type Page } from '@playwright/test'

// Creating an account is offered only when the deployment allows it (#452):
// `GET /api/auth/config` says so, and without it the sign-in page has no
// way into the registration form.

const mockApi = async (page: Page, authConfig: Record<string, unknown>) => {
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

test('with registration closed the sign-in page does not offer an account', async ({ page }) => {
  await mockApi(page, { github_client_id: '', allow_registration: false })
  await page.goto('/#/login')

  await expect(page.getByRole('button', { name: 'Sign In' })).toBeVisible()
  await expect(page.getByRole('link', { name: 'Register' })).toHaveCount(0)
  await expect(page.getByText("Don't have an account?")).toHaveCount(0)
})

test('an answer of an earlier API, without the field, counts as closed', async ({ page }) => {
  await mockApi(page, { github_client_id: '' })
  await page.goto('/#/login')

  await expect(page.getByRole('button', { name: 'Sign In' })).toBeVisible()
  await expect(page.getByRole('link', { name: 'Register' })).toHaveCount(0)
})

test('with registration open the page leads to the form and back', async ({ page }) => {
  await mockApi(page, { github_client_id: '', allow_registration: true })
  await page.goto('/#/login')

  await page.getByRole('link', { name: 'Register' }).click()
  await expect(page.getByRole('heading', { name: 'Create Account' })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Register' })).toBeVisible()

  await page.getByRole('link', { name: 'Sign In' }).click()
  await expect(page.getByRole('button', { name: 'Sign In' })).toBeVisible()
})
