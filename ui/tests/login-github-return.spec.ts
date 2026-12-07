import { test, expect, type Page } from '@playwright/test'

// GitHub sends the browser back to `/login?code=...`, a path outside the
// hash where this app's routes live. The return has to reach the Login
// route, which exchanges the code once and takes it out of the address
// (#453).

const mockApi = async (page: Page, github: { status: number; json: unknown }) => {
  const codes: string[] = []
  await page.route('**/api/**', async (route) => {
    const request = route.request()
    const url = new URL(request.url())
    if (url.pathname === '/api/auth/config') {
      return route.fulfill({ json: { github_client_id: 'gh-client' } })
    }
    if (url.pathname === '/api/auth/login/github') {
      codes.push(request.postDataJSON().code)
      return route.fulfill(github)
    }
    if (url.pathname === '/api/auth/me') {
      return route.fulfill({ status: 401, json: { message: 'Unauthorized' } })
    }
    return route.fulfill({ json: [] })
  })
  return codes
}

test('the return from GitHub signs the user in and leaves the stream open', async ({ page }) => {
  const codes = await mockApi(page, {
    status: 200,
    json: {
      access_token: 'app-token',
      token_type: 'bearer',
      user_id: 'user-1',
      email: 'reader@example.com',
      role: 'user',
    },
  })

  await page.goto('/login?code=abc123&state=x')

  await expect.poll(() => codes).toEqual(['abc123'])
  await page.waitForURL((url) => url.pathname === '/' && url.hash === '#/')
  expect(page.url()).not.toContain('code=')
  expect(await page.evaluate(() => localStorage.getItem('token'))).toBe('app-token')
})

test('a refused code shows the sign-in form, and a reload does not send it again', async ({
  page,
}) => {
  const codes = await mockApi(page, { status: 403, json: { message: 'refused' } })

  await page.goto('/login?code=used-once')

  await expect(page.getByText('GitHub Login Failed')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Sign In', exact: true })).toBeVisible()
  expect(page.url()).not.toContain('code=')

  await page.reload()
  await expect(page.getByRole('button', { name: 'Sign In', exact: true })).toBeVisible()
  expect(codes).toEqual(['used-once'])
})

test('the sign-in page opened without a code asks GitHub for nothing', async ({ page }) => {
  const codes = await mockApi(page, { status: 500, json: {} })

  await page.goto('/#/login')

  await expect(page.getByRole('button', { name: 'Sign in with GitHub' })).toBeVisible()
  expect(codes).toEqual([])
})
