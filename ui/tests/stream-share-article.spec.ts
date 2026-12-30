import { test, expect, type Page } from '@playwright/test'

// Share an article to Bluesky from the side column (#379): the text is
// proposed, reviewed and edited, and only then posted. Admins only, and only
// when the deployment has a Bluesky account, whose handle the auth config
// names to a signed-in caller (`bluesky_handle`, #483).

const LINK = 'https://example.com/derby'

const STREAM = `<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>Moirai Aggregated Stream</title>
    <link>http://localhost</link>
    <description>Aggregated stream</description>
    <item>
      <title>Derby Result</title>
      <link>${LINK}</link>
      <description>Derby Result summary</description>
      <pubDate>Mon, 01 Jan 2024 10:00:00 +0000</pubDate>
      <guid isPermaLink="true">${LINK}</guid>
      <category domain="section">main</category>
      <source><title>Example Feed</title></source>
    </item>
    <item>
      <title>Budget Vote</title>
      <link>https://example.com/budget</link>
      <description>Budget Vote summary</description>
      <pubDate>Mon, 01 Jan 2024 09:00:00 +0000</pubDate>
      <guid isPermaLink="true">https://example.com/budget</guid>
      <category domain="section">main</category>
      <source><title>Example Feed</title></source>
    </item>
  </channel>
</rss>`

// The text only: the link goes out as a card beside it.
const PROPOSED = 'Derby ends two-one'

interface Options {
  role?: 'admin' | 'user' | null
  blueskyEnabled?: boolean
  // What the preview route answers beside the text.
  preview?: Record<string, unknown>
  // Holds each preview answer until it is called.
  holdPreview?: Promise<void>
  // What the share route answers; a refusal keeps the text.
  shareStatus?: number
  // How many times the auth config answers 500 before it works.
  configFailures?: number
  // What the chat answers.
  chatAnswer?: string
}

interface Calls {
  config: number
  preview: Record<string, unknown>[]
  share: Record<string, unknown>[]
}

const mockApi = async (page: Page, options: Options = {}): Promise<Calls> => {
  const { role = 'admin', blueskyEnabled = true, shareStatus = 200, configFailures = 0 } = options
  const handle = blueskyEnabled ? 'moirai.bsky.social' : ''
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
      if (calls.config <= configFailures) {
        return route.fulfill({ status: 500, json: { message: 'Internal Server Error' } })
      }
      // As the server: the handle is for a signed-in caller only.
      const signedIn = Boolean(request.headers()['authorization'])
      return route.fulfill({ json: signedIn ? { bluesky_handle: handle } : {} })
    }
    if (path === '/api/auth/me') {
      return role
        ? route.fulfill({ json: { id: 'u1', email: 'a@localhost.local', role } })
        : route.fulfill({ status: 401, json: { message: 'Unauthorized' } })
    }
    if (path === '/api/articles/share/preview') {
      calls.preview.push(request.postDataJSON())
      if (options.holdPreview) await options.holdPreview
      return route.fulfill({
        json: { text: PROPOSED, link: LINK, max_chars: 300, generated: true, ...options.preview },
      })
    }
    if (path === '/api/articles/share') {
      calls.share.push(request.postDataJSON())
      return shareStatus === 200
        ? route.fulfill({
            json: { status: 'shared', uri: 'at://x', url: 'https://bsky.app/profile/me/post/1' },
          })
        : route.fulfill({ status: shareStatus, json: { error: 'Bluesky post failed' } })
    }
    if (path === '/api/chat' && request.method() === 'POST') {
      return route.fulfill({ json: { response: options.chatAnswer ?? 'An answer.' } })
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

const open = async (page: Page) => {
  await page.goto('/#/stream')
  await page.getByRole('button', { name: 'Discuss Derby Result', exact: true }).click()
  await expect(panel(page).getByRole('heading', { name: 'Derby Result' })).toBeVisible()
}

test('an admin is offered the action, and the proposed text is shown and editable', async ({
  page,
}) => {
  const calls = await mockApi(page)
  await open(page)

  await shareButton(page).click()

  await expect(textbox(page)).toHaveValue(PROPOSED)
  expect(calls.preview).toEqual([{ platform: 'bluesky', link: LINK }])
  expect(calls.share).toHaveLength(0)
  await expect(panel(page).getByText(String(300 - PROPOSED.length), { exact: true })).toBeVisible()

  await expect(panel(page).getByText('Posting as @moirai.bsky.social')).toBeVisible()
  await expect(panel(page).getByRole('status')).toHaveCount(0)

  await textbox(page).fill('My own words')
  await expect(textbox(page)).toHaveValue('My own words')
})

test('the reader is told when the model did not write the proposed text', async ({ page }) => {
  const warning = "The model could not write the post: this is the article's title."
  await mockApi(page, { preview: { generated: false, warning } })
  await open(page)

  await shareButton(page).click()

  await expect(textbox(page)).toHaveValue(PROPOSED)
  await expect(panel(page).getByRole('status')).toHaveText(warning)
})

test('the link is a card and takes none of the 300 characters', async ({ page }) => {
  await mockApi(page)
  await open(page)
  await shareButton(page).click()
  const post = panel(page).getByRole('button', { name: 'Post', exact: true })

  await expect(panel(page).getByText('attached as a card')).toBeVisible()

  await textbox(page).fill('x'.repeat(300))
  await expect(panel(page).getByText('0', { exact: true })).toBeVisible()
  await expect(post).toBeEnabled()

  await textbox(page).fill('x'.repeat(301))
  await expect(panel(page).getByText('-1', { exact: true })).toBeVisible()
  await expect(post).toBeDisabled()
})

test('an answer to an article that was left and opened again is not used', async ({ page }) => {
  let release = () => {}
  const holdPreview = new Promise<void>((done) => (release = done))
  const calls = await mockApi(page, { holdPreview })
  await open(page)
  await shareButton(page).click()
  await expect.poll(() => calls.preview.length).toBe(1)

  // The column stays open while another article and then the first again
  // are shown in it: the link is the same as when the request left, and its
  // answer must still not fill in the fresh form.
  await page.getByRole('button', { name: 'Discuss Budget Vote', exact: true }).click()
  await expect(panel(page).getByRole('heading', { name: 'Budget Vote' })).toBeVisible()
  await page.getByRole('button', { name: 'Discuss Derby Result', exact: true }).click()
  await expect(panel(page).getByRole('heading', { name: 'Derby Result' })).toBeVisible()
  release()
  await page.waitForTimeout(300)

  await expect(textbox(page)).toHaveCount(0)
  await expect(shareButton(page)).toBeEnabled()
})

test('Cancel discards the text and sends no share request', async ({ page }) => {
  const calls = await mockApi(page)
  await open(page)
  await shareButton(page).click()
  await textbox(page).fill('Never to be posted')

  await panel(page).getByRole('button', { name: 'Cancel' }).click()

  await expect(textbox(page)).toHaveCount(0)
  await expect(shareButton(page)).toBeVisible()
  expect(calls.share).toHaveLength(0)
})

test('Post sends the edited text and shows the link to the post', async ({ page }) => {
  const calls = await mockApi(page)
  await open(page)
  await shareButton(page).click()
  await textbox(page).fill(`Edited by the reader ${LINK}`)

  await panel(page).getByRole('button', { name: 'Post', exact: true }).click()

  await expect(panel(page).getByText('Shared')).toBeVisible()
  await expect(panel(page).getByRole('link', { name: 'Open the post' })).toHaveAttribute(
    'href',
    'https://bsky.app/profile/me/post/1'
  )
  expect(calls.share).toEqual([
    { platform: 'bluesky', link: LINK, text: `Edited by the reader ${LINK}` },
  ])
})

test('Post is disabled over the limit', async ({ page }) => {
  await mockApi(page)
  await open(page)
  await shareButton(page).click()

  await textbox(page).fill('x'.repeat(301))

  await expect(panel(page).getByRole('button', { name: 'Post', exact: true })).toBeDisabled()
  await expect(panel(page).getByText('-1', { exact: true })).toBeVisible()
})

test('an error keeps the text for another try', async ({ page }) => {
  const calls = await mockApi(page, { shareStatus: 502 })
  await open(page)
  await shareButton(page).click()
  await textbox(page).fill('Try again')

  await panel(page).getByRole('button', { name: 'Post', exact: true }).click()

  await expect(panel(page).getByRole('alert')).toHaveText('Bluesky post failed')
  await expect(textbox(page)).toHaveValue('Try again')
  await expect(panel(page).getByRole('button', { name: 'Post', exact: true })).toBeEnabled()
  expect(calls.share).toHaveLength(1)
})

const noAction = [
  ['a user who is not an admin', { role: 'user' }],
  ['a signed-out reader', { role: null }],
  ['a deployment without a Bluesky account', { blueskyEnabled: false }],
] as const

for (const [who, options] of noAction) {
  test(`no action for ${who}`, async ({ page }) => {
    const calls = await mockApi(page, options)
    await page.goto('/#/stream?open=article:' + LINK)
    // A signed-out reader gets no column: the stream is what shows.
    await expect(page.getByRole('link', { name: 'Derby Result' })).toBeVisible()
    if (options.role !== null) {
      await expect(panel(page).getByRole('heading', { name: 'Derby Result' })).toBeVisible()
      // Once the config has been read and rendered, the action is still absent.
      await expect.poll(() => calls.config).toBeGreaterThan(0)
      await page.evaluate(() => new Promise((done) => requestAnimationFrame(() => done(null))))
    }
    await expect(page.getByRole('button', { name: 'Share to Bluesky' })).toHaveCount(0)
  })
}

test('an auth config that failed is asked again when the column opens next', async ({ page }) => {
  const calls = await mockApi(page, { configFailures: 1 })
  await open(page)
  await expect.poll(() => calls.config).toBe(1)
  await expect(shareButton(page)).toHaveCount(0)

  await page.getByRole('button', { name: 'Close the side column' }).click()
  await page.getByRole('button', { name: 'Discuss Derby Result', exact: true }).click()

  await expect(shareButton(page)).toBeVisible()
  expect(calls.config).toBe(2)
})

// A post worked out in the conversation: each draft of an answer (a code
// block with no language) can be taken to the share field.
const DRAFT = "With Derby over, the risk isn't the score.\n\nIt may be the fixtures."
const ANSWER = [
  'Two drafts:',
  '```',
  'A first draft.',
  '```',
  'and',
  '```text',
  DRAFT,
  '```',
  'The second goes beyond the article.',
  '```js',
  'const notADraft = 1',
  '```',
].join('\n')
const useDraft = (page: Page) =>
  panel(page).getByRole('button', { name: 'Use as the Bluesky post' })

const ask = async (page: Page) => {
  await panel(page).getByRole('textbox', { name: 'Message' }).fill('Draft a post')
  await panel(page).getByRole('button', { name: 'Send' }).click()
  await expect(panel(page).getByText('A first draft.')).toBeVisible()
}

test('a draft of the conversation goes to the share field, and only Post posts it', async ({
  page,
}) => {
  const calls = await mockApi(page, { chatAnswer: ANSWER })
  await open(page)
  await ask(page)

  // Two drafts; the block that names a language is code.
  await expect(useDraft(page)).toHaveCount(2)
  await useDraft(page).nth(1).click()

  await expect(textbox(page)).toHaveValue(DRAFT)
  await expect(panel(page).getByRole('status')).toContainText('From the conversation')
  await expect(panel(page).getByText(String(300 - DRAFT.length), { exact: true })).toBeVisible()
  // No proposal was asked for, and nothing is out yet.
  expect(calls.preview).toHaveLength(0)
  expect(calls.share).toHaveLength(0)

  await panel(page).getByRole('button', { name: 'Post', exact: true }).click()

  await expect(panel(page).getByText('Shared')).toBeVisible()
  expect(calls.share).toEqual([{ platform: 'bluesky', link: LINK, text: DRAFT }])
})

test('a draft replaces a proposal being edited, and another draft replaces it', async ({
  page,
}) => {
  await mockApi(page, { chatAnswer: ANSWER })
  await open(page)
  await shareButton(page).click()
  await expect(textbox(page)).toHaveValue(PROPOSED)
  await ask(page)

  await useDraft(page).nth(1).click()
  await expect(textbox(page)).toHaveValue(DRAFT)

  await useDraft(page).nth(0).click()
  await expect(textbox(page)).toHaveValue('A first draft.')
})

test('a reader who cannot share sees the drafts without the button', async ({ page }) => {
  await mockApi(page, { chatAnswer: ANSWER, blueskyEnabled: false })
  await open(page)
  await ask(page)

  await expect(panel(page).getByText('It may be the fixtures.')).toBeVisible()
  await expect(useDraft(page)).toHaveCount(0)
})
