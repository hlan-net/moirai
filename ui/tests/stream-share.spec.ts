import { test, expect, type Page } from '@playwright/test'

// Sharing to Bluesky from the Stream page's side column (#379): the proposed
// text is shown for review and editing, and nothing is posted before the
// reader confirms. The action is absent where it cannot work.

const NS = 'https://github.com/hlan-net/moirai/ns/rss'

const item = (title: string, slug: string, id: string | null, categories = '') => `
    <item>
      <title>${title}</title>
      <link>https://example.com/${slug}</link>
      <description>${title} summary</description>
      <pubDate>Mon, 01 Jan 2024 10:00:00 +0000</pubDate>
      <guid isPermaLink="true"${id ? ` moirai:id="${id}"` : ''}>https://example.com/${slug}</guid>
      <category domain="section">main</category>${categories}
      <source><title>Example Feed</title></source>
    </item>`

const STREAM = `<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:moirai="${NS}">
  <channel>
    <title>Moirai Aggregated Stream</title>
    <link>http://localhost</link>
    <description>Aggregated stream</description>
    ${item(
      'Derby Result',
      'derby',
      'doc-derby',
      `
      <category domain="event" moirai:id="ev-1">Derby aftermath</category>`
    )}
    ${item('Opera Premiere', 'opera', 'doc-opera')}
    ${item('Old Cache Item', 'old', null)}
  </channel>
</rss>`

const EVENT = {
  _id: 'ev-1',
  title: 'Derby aftermath',
  description: 'What followed the derby.',
  kind: 'event',
  status: 'active',
  members: [{ type: 'article', id: 'https://example.com/derby' }],
}

interface Options {
  loggedIn?: boolean
  // What GET /api/share/status answers; a number is an error status.
  status?: { configured: boolean; handle: string | null } | number
  draftStatus?: number
  postStatus?: number
}

interface Calls {
  status: number
  drafts: string[]
  posts: { path: string; body: Record<string, unknown> }[]
}

const mockApi = async (
  page: Page,
  {
    loggedIn = true,
    status = { configured: true, handle: 'reader.bsky.social' },
    draftStatus = 200,
    postStatus = 200,
  }: Options = {}
): Promise<Calls> => {
  const calls: Calls = { status: 0, drafts: [], posts: [] }
  if (loggedIn) {
    await page.addInitScript(() => window.localStorage.setItem('token', 'test-token'))
  }
  await page.route('**/api/**', async (route) => {
    const request = route.request()
    const url = new URL(request.url())
    const method = request.method()
    if (url.pathname === '/api/stream.rss') {
      return route.fulfill({ status: 200, contentType: 'application/rss+xml', body: STREAM })
    }
    if (url.pathname === '/api/auth/me') {
      return loggedIn
        ? route.fulfill({ json: { id: 'u1', email: 'user@localhost.local', role: 'user' } })
        : route.fulfill({ status: 401, json: { message: 'Unauthorized' } })
    }
    if (url.pathname === '/api/share/status') {
      calls.status += 1
      return typeof status === 'number'
        ? route.fulfill({ status, json: { error: 'no' } })
        : route.fulfill({ json: { bluesky: status } })
    }
    if (url.pathname.endsWith('/share/draft') && method === 'POST') {
      calls.drafts.push(url.pathname)
      if (draftStatus !== 200) return route.fulfill({ status: draftStatus, json: { error: 'no' } })
      const article = url.pathname.startsWith('/api/articles/')
      return route.fulfill({
        json: article
          ? { text: 'A drawn derby.', link: 'https://example.com/derby' }
          : { text: 'The aftermath, in short.', link: null },
      })
    }
    if (url.pathname.endsWith('/share') && method === 'POST') {
      calls.posts.push({ path: url.pathname, body: request.postDataJSON() })
      return postStatus === 200
        ? route.fulfill({
            json: {
              status: 'shared',
              uri: 'at://did:plc:abc/app.bsky.feed.post/3kxyz',
              url: 'https://bsky.app/profile/reader.bsky.social/post/3kxyz',
            },
          })
        : route.fulfill({ status: postStatus, json: { error: 'Bluesky post failed' } })
    }
    if (url.pathname === '/api/issues/ev-1') return route.fulfill({ json: EVENT })
    if (url.pathname === '/api/chat/history' && method === 'POST') {
      return route.fulfill({ json: { _id: 'session-1', messages: [] } })
    }
    return route.fulfill({ json: [] })
  })
  return calls
}

const panel = (page: Page) => page.getByRole('complementary')
const share = (page: Page) => panel(page).getByRole('button', { name: 'Share to Bluesky' })
const postText = (page: Page) => panel(page).getByRole('textbox', { name: 'Post text' })
const postButton = (page: Page) => panel(page).getByRole('button', { name: 'Post to Bluesky' })

const openArticle = async (page: Page, title = 'Derby Result') => {
  await page.goto('/#/stream')
  await page.getByRole('button', { name: `Discuss ${title}`, exact: true }).click()
  await expect(panel(page).getByRole('heading', { name: title })).toBeVisible()
}

test('an article is shared with the text as the reader left it', async ({ page }) => {
  const calls = await mockApi(page)
  await openArticle(page)

  await share(page).click()

  await expect(postText(page)).toHaveValue('A drawn derby.')
  await expect(postText(page)).toBeFocused()
  await expect(panel(page).getByText('14 / 300')).toBeVisible()
  await expect(
    panel(page).getByText(/Posts as @reader\.bsky\.social, with a link to the article/)
  ).toBeVisible()
  // The proposal alone posts nothing.
  expect(calls.drafts).toEqual(['/api/articles/doc-derby/share/draft'])
  expect(calls.posts).toEqual([])

  await postText(page).fill('  My own words about the derby.  ')
  await postButton(page).click()

  await expect(panel(page).getByText('Posted to Bluesky.')).toBeVisible()
  await expect(panel(page).getByRole('link', { name: 'Open the post' })).toHaveAttribute(
    'href',
    'https://bsky.app/profile/reader.bsky.social/post/3kxyz'
  )
  expect(calls.posts).toEqual([
    {
      path: '/api/articles/doc-derby/share',
      body: { platform: 'bluesky', text: 'My own words about the derby.' },
    },
  ])
})

test('cancelling posts nothing and returns to the action', async ({ page }) => {
  const calls = await mockApi(page)
  await openArticle(page)

  await share(page).click()
  await postText(page).fill('Never mind.')
  await panel(page).getByRole('button', { name: 'Cancel' }).click()

  await expect(postText(page)).toHaveCount(0)
  await expect(share(page)).toBeFocused()
  expect(calls.posts).toEqual([])

  // Escape in the text cancels too, and leaves the column open.
  await share(page).click()
  await postText(page).press('Escape')

  await expect(postText(page)).toHaveCount(0)
  await expect(panel(page)).toBeVisible()
  expect(calls.posts).toEqual([])
})

test('a text that is empty or too long cannot be posted', async ({ page }) => {
  const calls = await mockApi(page)
  await openArticle(page)
  await share(page).click()

  await postText(page).fill('   ')
  await expect(postButton(page)).toBeDisabled()

  await postText(page).fill('x'.repeat(301))
  await expect(panel(page).getByText('301 / 300')).toBeVisible()
  await expect(postButton(page)).toBeDisabled()

  await postText(page).fill('x'.repeat(300))
  await expect(postButton(page)).toBeEnabled()
  expect(calls.posts).toEqual([])
})

test('a failed post keeps the text for another try', async ({ page }) => {
  const calls = await mockApi(page, { postStatus: 502 })
  await openArticle(page)
  await share(page).click()
  await postText(page).fill('Worth keeping.')
  await postButton(page).click()

  await expect(panel(page).getByRole('alert')).toHaveText('The post was not sent. Try again.')
  await expect(postText(page)).toHaveValue('Worth keeping.')
  await expect(postButton(page)).toBeEnabled()
  expect(calls.posts).toHaveLength(1)
})

test('a proposal that cannot be written says so', async ({ page }) => {
  await mockApi(page, { draftStatus: 500 })
  await openArticle(page)
  await share(page).click()

  await expect(panel(page).getByRole('alert')).toHaveText('A post could not be written. Try again.')
  await expect(share(page)).toBeEnabled()
  await expect(postText(page)).toHaveCount(0)
})

test('an event is shared through the issue route', async ({ page }) => {
  const calls = await mockApi(page)
  await openArticle(page)
  await panel(page).getByRole('button', { name: 'Derby aftermath' }).click()
  await expect(panel(page).getByRole('heading', { name: 'Derby aftermath' })).toBeVisible()

  await share(page).click()
  await expect(postText(page)).toHaveValue('The aftermath, in short.')
  // An issue has no address of its own to attach.
  await expect(panel(page).getByText(/with a link/)).toHaveCount(0)
  await postButton(page).click()

  await expect(panel(page).getByText('Posted to Bluesky.')).toBeVisible()
  expect(calls.posts).toEqual([
    {
      path: '/api/issues/ev-1/share',
      body: { platform: 'bluesky', text: 'The aftermath, in short.' },
    },
  ])
  // One check of the account serves both subjects.
  expect(calls.status).toBe(1)
})

test('a review does not follow the reader to another subject', async ({ page }) => {
  await mockApi(page)
  await openArticle(page)
  await share(page).click()
  await postText(page).fill('About the derby.')

  await page.getByRole('button', { name: 'Discuss Opera Premiere', exact: true }).click()

  await expect(panel(page).getByRole('heading', { name: 'Opera Premiere' })).toBeVisible()
  await expect(postText(page)).toHaveCount(0)
  await expect(share(page)).toBeVisible()
})

test('the action is absent without Bluesky credentials', async ({ page }) => {
  const calls = await mockApi(page, { status: { configured: false, handle: null } })
  await openArticle(page)

  await expect.poll(() => calls.status).toBe(1)
  await expect(panel(page).getByRole('textbox', { name: 'Message' })).toBeVisible()
  await expect(share(page)).toHaveCount(0)
})

test('the action is absent when the account cannot be checked', async ({ page }) => {
  const calls = await mockApi(page, { status: 500 })
  await openArticle(page)

  await expect.poll(() => calls.status).toBe(1)
  await expect(share(page)).toHaveCount(0)
  await expect(page).toHaveURL(/#\/stream/)
})

test('the action is absent for an article the stream does not identify', async ({ page }) => {
  await mockApi(page)
  await openArticle(page, 'Old Cache Item')

  await expect(panel(page).getByRole('textbox', { name: 'Message' })).toBeVisible()
  await expect(share(page)).toHaveCount(0)
})

test('nothing is offered without a login', async ({ page }) => {
  const calls = await mockApi(page, { loggedIn: false })
  await page.goto('/#/stream')
  await expect(page.getByRole('link', { name: 'Derby Result' })).toBeVisible()

  await expect(page.getByRole('button', { name: /Discuss/ })).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Share to Bluesky' })).toHaveCount(0)
  expect(calls.status).toBe(0)
})
