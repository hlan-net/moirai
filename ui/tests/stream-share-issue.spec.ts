import { test, expect, type Page } from '@playwright/test'

// Share an Event or a Trend to Bluesky from the side column (#474), with the
// review step of the article share (#379): the text is proposed, reviewed and
// edited, and only then posted. Admins only, and only when the deployment has
// a Bluesky account, whose handle the auth config names to a signed-in caller
// (`bluesky_handle`, #483). The post is text only.

const STREAM = `<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>Moirai Aggregated Stream</title>
    <link>http://localhost</link>
    <description>Aggregated stream</description>
    <item>
      <title>Derby Result</title>
      <link>https://example.com/derby</link>
      <description>Derby Result summary</description>
      <pubDate>Mon, 01 Jan 2024 10:00:00 +0000</pubDate>
      <guid isPermaLink="true">https://example.com/derby</guid>
      <category domain="section">main</category>
      <source><title>Example Feed</title></source>
    </item>
  </channel>
</rss>`

const ISSUES: Record<string, Record<string, unknown>> = {
  'ev-1': {
    _id: 'ev-1',
    kind: 'event',
    title: 'Derby Day',
    description: 'The derby was played.',
    members: [{ type: 'article', id: 'https://example.com/derby' }],
  },
  'tr-1': {
    _id: 'tr-1',
    kind: 'trend',
    title: 'Football Season',
    description: 'The season so far.',
    members: [{ type: 'issue', id: 'ev-1' }],
    nested_issues: [{ id: 'ev-1', title: 'Derby Day', kind: 'event', article_links: [] }],
  },
}

const PROPOSED = 'The derby ends two-one after a late goal.'
const POST_URL = 'https://bsky.app/profile/me/post/1'
const BUSY = 'This Issue is being shared to Bluesky right now. It is not posted twice.'
const UNFINISHED =
  'An earlier share of this Issue did not finish, and its post may have been published. Check the account before you post.'

interface Options {
  role?: 'admin' | 'user' | null
  blueskyEnabled?: boolean
  // What the preview answers: the model's text, a fallback, or "shared before".
  // Or another share of the Issue is under way, or one did not finish (#506).
  preview?: 'written' | 'fallback' | 'shared' | 'busy' | 'unfinished'
  // The share route refuses because another share took the Issue meanwhile.
  shareBusy?: boolean
  // The share route refuses unless the request names the earlier post (#494).
  shareShared?: boolean
  // The share route refuses until the reader has been told (#506).
  shareUnfinished?: boolean
  // What the share route answers; a refusal keeps the text.
  shareStatus?: number
  // Said by a share that went out but could not be recorded on the Issue.
  shareWarning?: string
}

interface Calls {
  config: number
  preview: { path: string; body: Record<string, unknown> }[]
  share: { path: string; body: Record<string, unknown> }[]
}

const mockApi = async (page: Page, options: Options = {}): Promise<Calls> => {
  const { role = 'admin', blueskyEnabled = true, preview = 'written', shareStatus = 200 } = options
  const calls: Calls = { config: 0, preview: [], share: [] }
  if (role) {
    await page.addInitScript(() => window.localStorage.setItem('token', 'test-token'))
  }
  await page.route('**/api/**', async (route) => {
    const request = route.request()
    const path = new URL(request.url()).pathname
    if (path === '/api/stream.rss') {
      return route.fulfill({ contentType: 'application/rss+xml', body: STREAM })
    }
    if (path === '/api/auth/config') {
      calls.config += 1
      // As the server: the handle is for a signed-in caller only.
      const signedIn = Boolean(request.headers()['authorization'])
      const handle = blueskyEnabled ? 'moirai.bsky.social' : ''
      return route.fulfill({ json: signedIn ? { bluesky_handle: handle } : {} })
    }
    if (path === '/api/auth/me') {
      return role
        ? route.fulfill({ json: { id: 'u1', email: 'a@localhost.local', role } })
        : route.fulfill({ status: 401, json: { message: 'Unauthorized' } })
    }
    if (/^\/api\/issues\/[^/]+\/share\/preview$/.test(path)) {
      calls.preview.push({ path, body: request.postDataJSON() })
      if (preview === 'shared' && request.postDataJSON().repost_of !== 'at://x') {
        return route.fulfill({
          status: 409,
          json: {
            error: 'This Issue was already shared to Bluesky',
            reason: 'shared',
            uri: 'at://x',
            url: POST_URL,
          },
        })
      }
      if (preview === 'busy') {
        return route.fulfill({ status: 409, json: { error: BUSY, reason: 'in_progress' } })
      }
      if (preview === 'unfinished') {
        return route.fulfill({
          json: {
            text: PROPOSED,
            generated: true,
            max_chars: 300,
            unfinished: true,
            warning: UNFINISHED,
          },
        })
      }
      return route.fulfill({
        json:
          preview === 'fallback'
            ? {
                text: 'Derby Day: The derby was played.',
                generated: false,
                max_chars: 300,
                warning:
                  "The model could not write the post. The text is the Issue's title and description.",
              }
            : { text: PROPOSED, generated: true, max_chars: 300 },
      })
    }
    if (/^\/api\/issues\/[^/]+\/share$/.test(path)) {
      calls.share.push({ path, body: request.postDataJSON() })
      if (options.shareShared && request.postDataJSON().repost_of !== 'at://x') {
        return route.fulfill({
          status: 409,
          json: { error: 'Shared', reason: 'shared', uri: 'at://x', url: POST_URL },
        })
      }
      if (options.shareUnfinished && !request.postDataJSON().after_unfinished) {
        return route.fulfill({ status: 409, json: { error: UNFINISHED, reason: 'unfinished' } })
      }
      if (options.shareBusy) {
        return route.fulfill({ status: 409, json: { error: BUSY, reason: 'in_progress' } })
      }
      return shareStatus === 200
        ? route.fulfill({
            json: {
              status: 'shared',
              uri: 'at://x',
              url: POST_URL,
              ...(options.shareWarning ? { warning: options.shareWarning } : {}),
            },
          })
        : route.fulfill({ status: shareStatus, json: { error: 'Bluesky post failed' } })
    }
    if (path.startsWith('/api/issues/')) {
      const issue = ISSUES[path.split('/').pop() as string]
      return issue ? route.fulfill({ json: issue }) : route.fulfill({ status: 404, json: {} })
    }
    if (path === '/api/chat/history' && request.method() === 'POST') {
      return route.fulfill({ json: { _id: 'session-1', messages: [] } })
    }
    return route.fulfill({ json: [] })
  })
  return calls
}

const panel = (page: Page) => page.getByRole('complementary')
const shareButton = (page: Page) => panel(page).getByRole('button', { name: 'Share to Bluesky' })
const textbox = (page: Page) => panel(page).getByRole('textbox', { name: 'Post to Bluesky' })
const postButton = (page: Page) => panel(page).getByRole('button', { name: 'Post', exact: true })

const open = async (page: Page, id = 'ev-1') => {
  await page.goto(`/#/stream?open=issue:${id}`)
  const title = ISSUES[id].title as string
  await expect(panel(page).getByRole('heading', { name: title })).toBeVisible()
}

test('an admin is offered the action on an Event, and the proposed text is editable', async ({
  page,
}) => {
  const calls = await mockApi(page)
  await open(page)

  await shareButton(page).click()

  await expect(textbox(page)).toHaveValue(PROPOSED)
  expect(calls.preview).toEqual([
    { path: '/api/issues/ev-1/share/preview', body: { platform: 'bluesky' } },
  ])
  expect(calls.share).toHaveLength(0)
  await expect(panel(page).getByText(String(300 - PROPOSED.length), { exact: true })).toBeVisible()

  await textbox(page).fill('My own words')
  await expect(textbox(page)).toHaveValue('My own words')
})

test('Cancel discards the text and sends no share request', async ({ page }) => {
  const calls = await mockApi(page)
  await open(page, 'tr-1')
  await shareButton(page).click()
  await textbox(page).fill('Never to be posted')

  await panel(page).getByRole('button', { name: 'Cancel' }).click()

  await expect(textbox(page)).toHaveCount(0)
  await expect(shareButton(page)).toBeVisible()
  expect(calls.share).toHaveLength(0)
})

test('Post sends the edited text, and nothing else, and shows the link to the post', async ({
  page,
}) => {
  const calls = await mockApi(page)
  await open(page, 'tr-1')
  await shareButton(page).click()
  await textbox(page).fill('Edited by the reader')

  await postButton(page).click()

  await expect(panel(page).getByRole('status')).toHaveText(/^\s*Shared/)
  await expect(panel(page).getByRole('link', { name: 'Open the post' })).toHaveAttribute(
    'href',
    POST_URL
  )
  expect(calls.share).toEqual([
    {
      path: '/api/issues/tr-1/share',
      body: { platform: 'bluesky', text: 'Edited by the reader' },
    },
  ])
})

test('a text the model did not write is marked as such', async ({ page }) => {
  await mockApi(page, { preview: 'fallback' })
  await open(page)

  await shareButton(page).click()

  await expect(textbox(page)).toHaveValue('Derby Day: The derby was played.')
  await expect(
    panel(page).getByText('The model could not write the post.', { exact: false })
  ).toBeVisible()
  await expect(postButton(page)).toBeEnabled()
})

test('an Issue shared before shows the earlier post and offers no text', async ({ page }) => {
  const calls = await mockApi(page, { preview: 'shared' })
  await open(page)

  await shareButton(page).click()

  await expect(panel(page).getByText('Already shared')).toBeVisible()
  await expect(panel(page).getByRole('link', { name: 'Open the post' })).toHaveAttribute(
    'href',
    POST_URL
  )
  await expect(textbox(page)).toHaveCount(0)
  expect(calls.share).toHaveLength(0)
})

test('an Issue shared before is posted again only by a choice of its own', async ({ page }) => {
  const calls = await mockApi(page, { preview: 'shared' })
  await open(page)
  await shareButton(page).click()

  await panel(page).getByRole('button', { name: 'Post again…' }).click()

  // The same review, and it says that this is another post.
  await expect(textbox(page)).toHaveValue(PROPOSED)
  await expect(panel(page).getByText('This will be another post.', { exact: false })).toBeVisible()
  await expect(panel(page).getByRole('link', { name: 'earlier one' })).toHaveAttribute(
    'href',
    POST_URL
  )
  await expect(postButton(page)).toHaveCount(0)
  expect(calls.share).toHaveLength(0)

  await textbox(page).fill('It went on')
  await panel(page).getByRole('button', { name: 'Post again', exact: true }).click()

  await expect(panel(page).getByRole('status')).toHaveText(/^\s*Shared/)
  await expect(panel(page).getByRole('button', { name: 'Post again…' })).toHaveCount(0)
  expect(calls.share).toEqual([
    {
      path: '/api/issues/ev-1/share',
      body: { platform: 'bluesky', repost_of: 'at://x', text: 'It went on' },
    },
  ])
})

test('a text refused because the Issue was shared meanwhile is kept for posting again', async ({
  page,
}) => {
  await mockApi(page, { shareShared: true })
  await open(page)
  await shareButton(page).click()
  await textbox(page).fill('My own words')
  await postButton(page).click()
  await expect(panel(page).getByText('Already shared')).toBeVisible()

  await panel(page).getByRole('button', { name: 'Post again…' }).click()

  await expect(textbox(page)).toHaveValue('My own words')
})

test('a cancelled second post is not carried into the next share', async ({ page }) => {
  const calls = await mockApi(page, { preview: 'shared' })
  await open(page)
  await shareButton(page).click()
  await panel(page).getByRole('button', { name: 'Post again…' }).click()
  await panel(page).getByRole('button', { name: 'Cancel' }).click()

  await shareButton(page).click()

  await expect(panel(page).getByText('Already shared')).toBeVisible()
  expect(calls.preview.at(-1)?.body).toEqual({ platform: 'bluesky' })
  expect(calls.share).toHaveLength(0)
})

test('a post that went out but was not recorded is shown as shared, with the warning', async ({
  page,
}) => {
  const shareWarning =
    'Shared, but the Issue could not be updated to record it. Do not post it again.'
  const calls = await mockApi(page, { shareWarning })
  await open(page)
  await shareButton(page).click()
  await expect(textbox(page)).toHaveValue(PROPOSED)

  await panel(page).getByRole('button', { name: 'Post', exact: true }).click()

  await expect(panel(page).getByText('Shared', { exact: false }).first()).toBeVisible()
  await expect(panel(page).getByRole('link', { name: 'Open the post' })).toHaveAttribute(
    'href',
    POST_URL
  )
  await expect(panel(page).getByRole('alert')).toHaveText(shareWarning)
  // Nothing is left to post again.
  await expect(textbox(page)).toHaveCount(0)
  await expect(shareButton(page)).toHaveCount(0)
  expect(calls.share).toHaveLength(1)
})

test('a share that is under way is said, and is not shown as an earlier post', async ({ page }) => {
  const calls = await mockApi(page, { preview: 'busy' })
  await open(page)

  await shareButton(page).click()

  await expect(panel(page).getByRole('alert')).toHaveText(BUSY)
  await expect(panel(page).getByText('Already shared')).toHaveCount(0)
  await expect(textbox(page)).toHaveCount(0)
  // The reader can ask again when the other share has ended.
  await expect(shareButton(page)).toBeVisible()
  expect(calls.share).toHaveLength(0)
})

test('a share that another one overtook keeps the text and says why', async ({ page }) => {
  const calls = await mockApi(page, { shareBusy: true })
  await open(page)
  await shareButton(page).click()
  await textbox(page).fill('Mine')

  await postButton(page).click()

  await expect(panel(page).getByRole('alert')).toHaveText(BUSY)
  await expect(panel(page).getByText('Already shared')).toHaveCount(0)
  await expect(textbox(page)).toHaveValue('Mine')
  expect(calls.share).toHaveLength(1)
})

test('a share that did not finish is said before the reader posts', async ({ page }) => {
  const calls = await mockApi(page, { preview: 'unfinished' })
  await open(page)

  await shareButton(page).click()

  await expect(textbox(page)).toHaveValue(PROPOSED)
  await expect(panel(page).getByText(UNFINISHED)).toBeVisible()

  await postButton(page).click()

  await expect(panel(page).getByRole('status')).toHaveText(/^\s*Shared/)
  expect(calls.share.map((call) => call.body)).toEqual([
    { platform: 'bluesky', text: PROPOSED, after_unfinished: true },
  ])
})

test('a reader who was not told of an unfinished share is told before it posts', async ({
  page,
}) => {
  // As with a text from the conversation: there was no warning before Post.
  const calls = await mockApi(page, { shareUnfinished: true })
  await open(page)
  await shareButton(page).click()
  await textbox(page).fill('Mine')
  await postButton(page).click()

  await expect(panel(page).getByRole('alert')).toHaveText(UNFINISHED)
  await expect(textbox(page)).toHaveValue('Mine')

  await postButton(page).click()

  await expect(panel(page).getByRole('status')).toHaveText(/^\s*Shared/)
  expect(calls.share.map((call) => call.body.after_unfinished)).toEqual([undefined, true])
})

test('an error keeps the text for another try', async ({ page }) => {
  const calls = await mockApi(page, { shareStatus: 502 })
  await open(page)
  await shareButton(page).click()
  await textbox(page).fill('Try again')

  await postButton(page).click()

  await expect(panel(page).getByRole('alert')).toHaveText('Bluesky post failed')
  await expect(textbox(page)).toHaveValue('Try again')
  await expect(postButton(page)).toBeEnabled()
  expect(calls.share).toHaveLength(1)
})

test('another subject opens beside the review and leaves it as it is', async ({ page }) => {
  const calls = await mockApi(page)
  await open(page, 'tr-1')
  await shareButton(page).click()
  await textbox(page).fill('About the season')

  // The trend holds the event: it opens in a column of its own.
  await panel(page).getByRole('button', { name: 'Derby Day', exact: true }).click()
  const event = page.getByRole('complementary', { name: 'Derby Day' })
  await expect(event.getByRole('heading', { name: 'Derby Day' })).toBeVisible()

  await expect(textbox(page)).toHaveValue('About the season')
  await expect(event.getByRole('button', { name: 'Share to Bluesky' })).toBeVisible()
  expect(calls.share).toHaveLength(0)
})

const noAction = [
  ['a user who is not an admin', { role: 'user' }],
  ['a signed-out reader', { role: null }],
  ['a deployment without a Bluesky account', { blueskyEnabled: false }],
] as const

for (const [who, options] of noAction) {
  test(`no action on an Event for ${who}`, async ({ page }) => {
    const calls = await mockApi(page, options)
    await page.goto('/#/stream?open=issue:ev-1')
    // A signed-out reader gets no column: the stream is what shows.
    await expect(page.getByRole('link', { name: 'Derby Result' }).first()).toBeVisible()
    if (options.role !== null) {
      await expect(panel(page).getByRole('heading', { name: 'Derby Day' })).toBeVisible()
      // Once the config has been read and rendered, the action is still absent.
      await expect.poll(() => calls.config).toBeGreaterThan(0)
      await page.evaluate(() => new Promise((done) => requestAnimationFrame(() => done(null))))
    }
    await expect(page.getByRole('button', { name: 'Share to Bluesky' })).toHaveCount(0)
  })
}
