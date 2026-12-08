import { test, expect, type Page } from '@playwright/test'
import { mockSignInApi } from './sign-in-api'

// GitHub sends the browser back to `/login?code=...&state=...`, a path
// outside the hash where this app's routes live. The return has to reach
// the Login route, which exchanges the code once, only for a sign-in this
// tab started, and takes it out of the address (#453).

const mockApi = async (page: Page, github: { status: number; json: unknown }) => {
  const codes: string[] = []
  await mockSignInApi(page, { github_client_id: 'gh-client' }, async (url, route) => {
    if (url.pathname !== '/api/auth/login/github') return false
    codes.push(route.request().postDataJSON().code)
    await route.fulfill(github)
    return true
  })
  return codes
}

const signedIn = {
  status: 200,
  json: {
    access_token: 'app-token',
    token_type: 'bearer',
    user_id: 'user-1',
    email: 'reader@example.com',
    role: 'user',
  },
}

// Leaves for GitHub from the sign-in page and answers with the state sent.
const leaveForGithub = async (page: Page): Promise<string> => {
  await page.route('https://github.com/**', (route) =>
    route.fulfill({ status: 200, contentType: 'text/html', body: '<title>github</title>' })
  )
  await page.goto('/#/login')
  await page.getByRole('button', { name: 'Sign in with GitHub' }).click()
  await page.waitForURL(/github\.com\/login\/oauth\/authorize/)
  const state = new URL(page.url()).searchParams.get('state') ?? ''
  expect(state).toMatch(/^[0-9a-f]{48}$/)
  return state
}

test('the return from GitHub signs the user in and leaves the stream open', async ({ page }) => {
  const codes = await mockApi(page, signedIn)
  const state = await leaveForGithub(page)

  await page.goto(`/login?code=abc123&state=${state}`)

  await expect.poll(() => codes).toEqual(['abc123'])
  await page.waitForURL((url) => url.pathname === '/' && url.hash === '#/')
  expect(page.url()).not.toContain('code=')
  expect(await page.evaluate(() => localStorage.getItem('token'))).toBe('app-token')
})

test('a refused code shows the sign-in form, and a reload does not send it again', async ({
  page,
}) => {
  const codes = await mockApi(page, { status: 400, json: { message: 'GitHub Error: bad code' } })
  const state = await leaveForGithub(page)

  await page.goto(`/login?code=used-once&state=${state}`)

  await expect(page.getByText('GitHub Login Failed')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Sign In', exact: true })).toBeVisible()
  expect(page.url()).not.toContain('code=')

  await page.reload()
  await expect(page.getByRole('button', { name: 'Sign In', exact: true })).toBeVisible()
  expect(codes).toEqual(['used-once'])
})

test('a code that this tab did not ask for is not exchanged', async ({ page }) => {
  const codes = await mockApi(page, signedIn)

  // A link from somewhere else: no sign-in was started here.
  await page.goto('/login?code=somebody-elses&state=made-up')
  await expect(page.getByText('GitHub Login Failed')).toBeVisible()
  expect(page.url()).not.toContain('code=')

  // A sign-in was started, but the return carries another state, or none.
  await leaveForGithub(page)
  await page.goto('/login?code=somebody-elses&state=another')
  await expect(page.getByText('GitHub Login Failed')).toBeVisible()
  await leaveForGithub(page)
  await page.goto('/login?code=somebody-elses')
  await expect(page.getByText('GitHub Login Failed')).toBeVisible()

  expect(codes).toEqual([])
  expect(await page.evaluate(() => localStorage.getItem('token'))).toBeNull()
})

test('a state is good for one return', async ({ page }) => {
  const codes = await mockApi(page, { status: 400, json: { message: 'GitHub Error: bad code' } })
  const state = await leaveForGithub(page)

  await page.goto(`/login?code=first&state=${state}`)
  await expect(page.getByText('GitHub Login Failed')).toBeVisible()
  await page.goto(`/login?code=second&state=${state}`)
  await expect(page.getByText('GitHub Login Failed')).toBeVisible()

  expect(codes).toEqual(['first'])
})

test('the sign-in page opened without a code asks GitHub for nothing', async ({ page }) => {
  const codes = await mockApi(page, { status: 500, json: {} })

  await page.goto('/#/login')

  await expect(page.getByRole('button', { name: 'Sign in with GitHub' })).toBeVisible()
  expect(codes).toEqual([])
})

test('a refusal at GitHub comes back to the sign-in form and says so', async ({ page }) => {
  const codes = await mockApi(page, signedIn)
  const state = await leaveForGithub(page)

  await page.goto(`/login?error=access_denied&error_description=denied&state=${state}`)

  await expect(page.getByText('GitHub sign-in was cancelled')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Sign In', exact: true })).toBeVisible()
  expect(page.url()).not.toContain('error=')
  expect(codes).toEqual([])

  // The state went with the refusal: a code sent after it is not exchanged.
  await page.goto(`/login?code=late&state=${state}`)
  await expect(page.getByText('GitHub Login Failed')).toBeVisible()
  expect(codes).toEqual([])
})

test('another error from GitHub is shown as a failed sign-in', async ({ page }) => {
  await mockApi(page, signedIn)

  await page.goto('/login?error=redirect_uri_mismatch')

  await expect(page.getByText('GitHub Login Failed')).toBeVisible()
  expect(page.url()).not.toContain('error=')
})

test('the callback path opened by itself shows the sign-in form', async ({ page }) => {
  const codes = await mockApi(page, signedIn)

  await page.goto('/login')

  await expect(page.getByRole('button', { name: 'Sign In', exact: true })).toBeVisible()
  await page.waitForURL((url) => url.pathname === '/' && url.hash === '#/login')
  expect(codes).toEqual([])
})

test('a GitHub user without an account is told that registration is closed', async ({ page }) => {
  const refusal = 'Registration is closed; ask an admin for an account'
  const codes = await mockApi(page, { status: 403, json: { message: refusal } })
  const state = await leaveForGithub(page)

  await page.goto(`/login?code=newcomer&state=${state}`)

  await expect(page.getByText(refusal)).toBeVisible()
  await expect(page.getByText('GitHub Login Failed')).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Sign In', exact: true })).toBeVisible()
  expect(codes).toEqual(['newcomer'])
})

test('a failure that is not a refusal keeps the general message', async ({ page }) => {
  await mockApi(page, { status: 500, json: { message: 'GitHub Authentication Failed' } })
  const state = await leaveForGithub(page)

  await page.goto(`/login?code=broken&state=${state}`)

  await expect(page.getByText('GitHub Login Failed')).toBeVisible()
})

test('a stored token that no longer holds does not cost the return its code', async ({ page }) => {
  const codes = await mockApi(page, signedIn)
  const state = await leaveForGithub(page)
  // The session this browser had ended while it was away at GitHub.
  await page.addInitScript(() => localStorage.setItem('token', 'expired-token'))

  await page.goto(`/login?code=abc123&state=${state}`)

  await expect.poll(() => codes).toEqual(['abc123'])
  await page.waitForURL((url) => url.pathname === '/' && url.hash === '#/')
  expect(await page.evaluate(() => localStorage.getItem('token'))).toBe('app-token')
})
