import { test, expect, type Page } from '@playwright/test'

// The Stream page's side columns (#376): one opens beside the stream on an
// article or on an event/trend and holds the conversation about it; another
// subject opens in a column of its own beside it, and each closes only when
// the reader closes it. No reload or refetch of the stream. Logged-in users only.

const NS = 'https://github.com/hlan-net/moirai/ns/rss'

const item = (title: string, slug: string, categories = '') => `
    <item>
      <title>${title}</title>
      <link>https://example.com/${slug}</link>
      <description>${title} summary</description>
      <pubDate>Mon, 01 Jan 2024 10:00:00 +0000</pubDate>
      <guid isPermaLink="true">https://example.com/${slug}</guid>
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
      `
      <category domain="event" moirai:id="ev-1">Derby aftermath</category>
      <category domain="trend" moirai:id="tr-1">League finances</category>`
    )}
    ${item('Opera Premiere', 'opera')}
    ${item(
      'Budget Vote',
      'budget',
      `
      <category domain="event" moirai:id="ev-2">Budget talks</category>
      <category domain="event" moirai:id="ev-3">Coalition row</category>`
    )}
    ${item(
      'Storm Warning',
      'storm',
      `
      <category domain="event" moirai:id="ev-auto" moirai:origin="event_group" moirai:sources="3">Storm hits the coast</category>`
    )}
    ${item(
      'Flood Report',
      'flood',
      `
      <category domain="event" moirai:id="ev-langs" moirai:origin="event_group" moirai:sources="2" moirai:languages="2">River floods the town</category>`
    )}
  </channel>
</rss>`

const ISSUES: Record<string, object> = {
  'ev-1': {
    _id: 'ev-1',
    title: 'Derby aftermath',
    description: 'What followed the derby.',
    kind: 'event',
    status: 'active',
    members: [
      { type: 'article', id: 'https://example.com/derby' },
      { type: 'article', id: 'https://elsewhere.example/report' },
    ],
  },
  // A member that is not a web address must not become a link.
  'ev-odd': {
    _id: 'ev-odd',
    title: 'Odd members',
    description: '',
    kind: 'event',
    status: 'active',
    members: [
      { type: 'article', id: 'https://example.com/derby' },
      { type: 'article', id: 'javascript:alert(1)' },
    ],
  },
  // An Event of the event grouping (#378): three publishers, four articles.
  'ev-auto': {
    _id: 'ev-auto',
    title: 'Storm hits the coast',
    description: '',
    kind: 'event',
    status: 'active',
    origin: 'event_group',
    members: [
      { type: 'article', id: 'https://example.com/storm' },
      { type: 'article', id: 'https://news.example/storm' },
      { type: 'article', id: 'https://news.example/storm-later' },
      { type: 'article', id: 'https://uutiset.example/myrsky' },
    ],
    event: {
      articles: [
        { id: 'a1', publisher: 'example.com' },
        { id: 'a2', publisher: 'news.example' },
        { id: 'a3', publisher: 'news.example' },
        { id: 'a4', publisher: 'uutiset.example' },
        // Damaged entries are not publishers, as in the members view.
        // Another publisher's text again is not a source (copy_of).
        { id: 'a7', publisher: 'copy.example', copy_of: 'a1' },
        { id: 'a5', publisher: '' },
        { id: 'a6', publisher: ['news.example'] },
        null,
      ],
    },
  },
  // An Event whose articles are in two languages (#469).
  'ev-langs': {
    _id: 'ev-langs',
    title: 'River floods the town',
    description: '',
    kind: 'event',
    status: 'active',
    origin: 'event_group',
    members: [
      { type: 'article', id: 'https://example.com/flood' },
      { type: 'article', id: 'https://uutiset.example/tulva' },
    ],
    event: {
      articles: [
        { id: 'f1', publisher: 'example.com' },
        { id: 'f2', publisher: 'uutiset.example' },
      ],
      // Listed twice or damaged is not another language, as in the members view.
      languages: ['en', 'fi', 'fi', '', null],
    },
  },
  // A trend holds events, not articles: its articles come through them.
  'tr-1': {
    _id: 'tr-1',
    title: 'League finances',
    description: '',
    kind: 'trend',
    status: 'active',
    members: [{ type: 'issue', id: 'ev-1' }],
    nested_issues: [
      {
        id: 'ev-1',
        title: 'Derby aftermath',
        kind: 'event',
        article_links: ['https://example.com/derby', 'https://elsewhere.example/report'],
      },
    ],
  },
  // A Trend of the trend linking (#393): its events say when they were
  // reported, one has lost its articles and one no longer exists.
  'tr-auto': {
    _id: 'tr-auto',
    title: 'Storms of the autumn',
    description: '',
    kind: 'trend',
    status: 'active',
    origin: 'trend_link',
    members: [
      { type: 'issue', id: 'ev-first' },
      { type: 'issue', id: 'ev-auto' },
      { type: 'issue', id: 'ev-middle' },
    ],
    nested_issues: [
      {
        id: 'ev-first',
        title: 'First storm of the season',
        kind: 'event',
        article_links: [],
        first_published: '2026-10-03T08:00:00+00:00',
        last_published: '2026-10-04T09:00:00+00:00',
        gone: true,
      },
      {
        id: 'ev-auto',
        title: 'Storm hits the coast',
        kind: 'event',
        article_links: ['https://example.com/storm', 'https://news.example/storm'],
        first_published: '2026-12-01T08:00:00+00:00',
        last_published: '2026-12-02T09:00:00+00:00',
        sources: 3,
        languages: 2,
        archived: false,
      },
      {
        id: 'ev-middle',
        title: 'Ferries cancelled',
        kind: 'event',
        article_links: [],
        first_published: '2026-11-10T08:00:00+00:00',
        last_published: '2026-11-10T19:00:00+00:00',
        sources: 2,
        languages: 1,
        archived: true,
      },
    ],
    parent_issues: [],
  },
  // An Event that two Trends hold.
  'ev-in-trends': {
    _id: 'ev-in-trends',
    title: 'Ferries cancelled',
    description: '',
    kind: 'event',
    status: 'active',
    origin: 'event_group',
    members: [{ type: 'article', id: 'https://example.com/ferries' }],
    nested_issues: [],
    parent_issues: [
      { id: 'tr-auto', title: 'Storms of the autumn', kind: 'trend', origin: 'trend_link' },
      { id: 'tr-1', title: 'League finances', kind: 'trend', origin: null },
    ],
  },
}

interface Calls {
  stream: number
  api: string[]
  chatBodies: Record<string, unknown>[]
  saved: Record<string, unknown>[]
}

const mockApi = async (
  page: Page,
  {
    loggedIn = true,
    stored = [] as object[],
    // The subject the stored conversation is about; every subject when unset.
    storedFor,
  }: { loggedIn?: boolean; stored?: object[]; storedFor?: string } = {}
): Promise<Calls> => {
  const calls: Calls = { stream: 0, api: [], chatBodies: [], saved: [] }
  if (loggedIn) {
    await page.addInitScript(() => window.localStorage.setItem('token', 'test-token'))
  }
  await page.route('**/api/**', async (route) => {
    const request = route.request()
    const url = new URL(request.url())
    const method = request.method()
    if (url.pathname === '/api/stream.rss') {
      calls.stream += 1
      return route.fulfill({ status: 200, contentType: 'application/rss+xml', body: STREAM })
    }
    calls.api.push(`${method} ${url.pathname}${url.search}`)
    if (url.pathname === '/api/auth/me') {
      return loggedIn
        ? route.fulfill({ json: { id: 'u1', email: 'user@localhost.local', role: 'user' } })
        : route.fulfill({ status: 401, json: { message: 'Unauthorized' } })
    }
    if (url.pathname.startsWith('/api/issues/')) {
      const issue = ISSUES[url.pathname.split('/').pop() as string]
      return issue ? route.fulfill({ json: issue }) : route.fulfill({ status: 404, json: {} })
    }
    if (url.pathname === '/api/chat/history' && method === 'GET') {
      const mine = !storedFor || url.searchParams.get('entity_id') === storedFor
      return route.fulfill({ json: mine ? stored : [] })
    }
    if (url.pathname === '/api/chat/history' && method === 'POST') {
      return route.fulfill({ json: { _id: 'session-1', messages: [] } })
    }
    if (url.pathname.startsWith('/api/chat/history/') && method === 'PUT') {
      calls.saved.push(request.postDataJSON())
      return route.fulfill({ json: { _id: 'session-1' } })
    }
    if (url.pathname === '/api/chat' && method === 'POST') {
      calls.chatBodies.push(request.postDataJSON())
      return route.fulfill({
        json: {
          response: 'It ended **two–one**.',
          tool_calls: [],
          timing_ms: 1234,
          llm: {
            provider: 'aisa',
            model: 'chat-default',
            served_model: 'llama3.2:3b',
            catalog_entry: 'cluster-chat',
            endpoint: 'http://aisa.example/v1',
            llm_turns: 2,
            prompt_tokens: 900,
            completion_tokens: 40,
          },
        },
      })
    }
    return route.fulfill({ json: [] })
  })
  return calls
}

const panel = (page: Page) => page.getByRole('complementary')
// One column among several, by the heading that names it.
const column = (page: Page, name: string) => page.getByRole('complementary', { name })
const closeIn = (page: Page, name: string) =>
  column(page, name).getByRole('button', { name: 'Close the side column' })
const discuss = (page: Page, title: string) =>
  page.getByRole('button', { name: `Discuss ${title}`, exact: true })

test('opens on an article beside the stream and closes without refetching', async ({ page }) => {
  const calls = await mockApi(page)
  await page.goto('/#/stream')
  await expect(page.getByRole('link', { name: 'Derby Result' })).toBeVisible()
  await expect(panel(page)).toHaveCount(0)

  await discuss(page, 'Derby Result').click()

  await expect(panel(page)).toBeVisible()
  await expect(panel(page).getByRole('heading', { name: 'Derby Result' })).toBeVisible()
  await expect(panel(page).getByText('Derby Result summary')).toBeVisible()
  await expect(page).toHaveURL(/open=article/)
  // The stream is still there, beside the column.
  await expect(page.getByRole('link', { name: 'Opera Premiere' })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Close the side column' })).toBeFocused()

  await page.getByRole('button', { name: 'Close the side column' }).click()

  await expect(panel(page)).toHaveCount(0)
  await expect(page).not.toHaveURL(/open=/)
  await expect(discuss(page, 'Derby Result')).toBeFocused()
  expect(calls.stream).toBe(1)
})

test('a conversation is sent with its subject, shown and saved', async ({ page }) => {
  const calls = await mockApi(page)
  await page.goto('/#/stream')
  await discuss(page, 'Derby Result').click()

  await panel(page).getByRole('textbox', { name: 'Message' }).fill('How did it end?')
  await panel(page).getByRole('button', { name: 'Send' }).click()

  await expect(panel(page).getByText('How did it end?')).toBeVisible()
  await expect(panel(page).getByText('It ended two–one.')).toBeVisible()
  await expect(panel(page).locator('.markdown strong')).toHaveText('two–one')

  const body = calls.chatBodies[0] as { message: string; context: Record<string, any> }
  expect(body.message).toBe('How did it end?')
  expect(body.context.type).toBe('article')
  expect(body.context.entity_id).toBe('https://example.com/derby')
  expect(body.context.entity_data.title).toBe('Derby Result')
  // The server picks the model: the page sends none.
  expect(body).not.toHaveProperty('model')
  expect(body).not.toHaveProperty('llm_endpoint')

  await expect.poll(() => calls.saved.length).toBe(1)
  expect(calls.saved[0].messages as unknown[]).toHaveLength(2)
})

test('an answer says which model gave it, and the conversation keeps that', async ({ page }) => {
  const calls = await mockApi(page)
  await page.goto('/#/stream')
  await discuss(page, 'Derby Result').click()

  await panel(page).getByRole('textbox', { name: 'Message' }).fill('How did it end?')
  await panel(page).getByRole('button', { name: 'Send' }).click()

  // Nothing about the model shows until the small "i" of the answer is pressed.
  const answeredBy = panel(page).locator('.chat-llm')
  const info = panel(page).getByRole('button', { name: 'What answered this' })
  await expect(panel(page).getByText('It ended two–one.')).toBeVisible()
  await expect(answeredBy).toHaveCount(0)
  await expect(info).toHaveAttribute('aria-expanded', 'false')
  await info.click()
  await expect(info).toHaveAttribute('aria-expanded', 'true')
  const rows = await answeredBy
    .locator('dt')
    .evaluateAll((terms) => terms.map((dt) => [dt.textContent, dt.nextElementSibling?.textContent]))
  expect(rows).toEqual([
    ['Model', 'chat-default'],
    ['Answered as', 'llama3.2:3b'],
    ['Provider', 'AISA'],
    ['Endpoint', 'http://aisa.example/v1'],
    ['Model catalog', 'cluster-chat'],
    ['Model calls', '2'],
    ['Tokens', '900 in, 40 out'],
    ['Time', '1.2 s'],
  ])

  await info.click()
  await expect(answeredBy).toHaveCount(0)

  await expect.poll(() => calls.saved.length).toBe(1)
  const saved = calls.saved[0] as { messages: any[]; model: string; llm_endpoint: string }
  expect(saved.messages[1].llm.served_model).toBe('llama3.2:3b')
  expect(saved.model).toBe('llama3.2:3b')
  expect(saved.llm_endpoint).toBe('aisa')
})

test('the conversation is copied as Markdown, with its subject and what answered', async ({
  page,
}) => {
  // The page's own clipboard call is kept, so the test reads what was copied.
  await page.addInitScript(() => {
    Object.defineProperty(navigator, 'clipboard', {
      value: {
        writeText: async (text: string) => {
          ;(window as unknown as { copied: string }).copied = text
        },
      },
      configurable: true,
    })
  })
  await mockApi(page)
  await page.goto('/#/stream')
  await discuss(page, 'Derby Result').click()

  // Nothing to copy before anything is said.
  await expect(panel(page).getByRole('button', { name: 'Copy conversation' })).toHaveCount(0)

  await panel(page).getByRole('textbox', { name: 'Message' }).fill('How did it end?')
  await panel(page).getByRole('button', { name: 'Send' }).click()
  await expect(panel(page).getByText('It ended two–one.')).toBeVisible()

  await panel(page).getByRole('button', { name: 'Copy conversation' }).click()
  await expect(panel(page).getByRole('button', { name: 'Copied' })).toBeVisible()
  await expect(panel(page).getByText('Copied', { exact: true })).toBeVisible()

  const copied = await page.evaluate(() => (window as unknown as { copied: string }).copied)
  expect(copied).toContain('# Derby Result')
  expect(copied).toContain('- Subject: article')
  expect(copied).toContain('- Source: Example Feed')
  expect(copied).toContain('- Link: https://example.com/derby')
  expect(copied).toContain('- Published: 2024-01-01T10:00:00.000Z')
  expect(copied).toContain('Derby aftermath (`ev-1`)')
  expect(copied).toContain('- Summary: Derby Result summary')
  expect(copied).toContain('- Conversation id: `session-1`')
  expect(copied).toContain('- Models: llama3.2:3b')
  expect(copied).toMatch(/- Copied: \d{4}-\d\d-\d\dT/)
  expect(copied).toMatch(/### You · \d{4}-\d\d-\d\dT[^\n]*\n\nHow did it end\?/)
  // The answer as the model wrote it, not as the page drew it.
  expect(copied).toContain('It ended **two–one**.')
  // Under the answer, the rows its "i" shows.
  expect(copied).toContain(
    [
      '- Model: chat-default',
      '- Answered as: llama3.2:3b',
      '- Provider: AISA',
      '- Endpoint: http://aisa.example/v1',
      '- Model catalog: cluster-chat',
      '- Model calls: 2',
      '- Tokens: 900 in, 40 out',
      '- Time: 1.2 s',
    ].join('\n')
  )
})

test('a copied conversation about an event names the event', async ({ page }) => {
  // No clipboard API, as on a page served over plain http: the older way is used.
  await page.addInitScript(() => {
    Object.defineProperty(navigator, 'clipboard', { value: undefined, configurable: true })
    document.execCommand = () => {
      const area = document.activeElement as HTMLTextAreaElement
      ;(window as unknown as { copied: string }).copied = area.value
      return true
    }
  })
  await mockApi(page)
  await page.goto('/#/stream?open=issue:ev-1')
  await expect(panel(page).getByRole('heading', { name: 'Derby aftermath' })).toBeVisible()

  await panel(page).getByRole('textbox', { name: 'Message' }).fill('How did it end?')
  await panel(page).getByRole('button', { name: 'Send' }).click()
  await expect(panel(page).getByText('It ended two–one.')).toBeVisible()
  await panel(page).getByRole('button', { name: 'Copy conversation' }).click()
  await expect(panel(page).getByRole('button', { name: 'Copied' })).toBeVisible()

  const copied = await page.evaluate(() => (window as unknown as { copied: string }).copied)
  expect(copied).toContain('# Derby aftermath')
  expect(copied).toContain('- Subject: event')
  expect(copied).toContain('- Id: `ev-1`')
  expect(copied).toContain('- Status: active')
  expect(copied).toContain('- Members: 2 article(s)')
  expect(copied).toContain('- Description: What followed the derby.')
})

test('a stored answer shows its model; one stored before that shows none', async ({ page }) => {
  await mockApi(page, {
    stored: [
      {
        _id: 'session-9',
        messages: [
          { role: 'user', content: 'Who scored?' },
          { role: 'assistant', content: 'The captain.' },
          { role: 'user', content: 'When?' },
          {
            role: 'assistant',
            content: 'Late.',
            llm: { provider: 'ollama', model: 'qwen3:1.7b', endpoint: { not: 'text' } },
          },
        ],
      },
    ],
  })
  await page.goto('/#/stream')
  await discuss(page, 'Derby Result').click()

  await expect(panel(page).getByText('Late.')).toBeVisible()
  const info = panel(page).getByRole('button', { name: 'What answered this' })
  await expect(info).toHaveCount(1)
  await info.click()
  await expect(panel(page).locator('.chat-llm dt')).toHaveText(['Model', 'Provider'])
  await expect(panel(page).locator('.chat-llm dd')).toHaveText(['qwen3:1.7b', 'Ollama'])
})

test('an earlier conversation about the same subject continues', async ({ page }) => {
  const calls = await mockApi(page, {
    stored: [
      {
        _id: 'session-9',
        messages: [
          { role: 'user', content: 'Who scored?' },
          { role: 'assistant', content: 'The captain.' },
        ],
      },
    ],
  })
  await page.goto('/#/stream')
  await discuss(page, 'Derby Result').click()

  await expect(panel(page).getByText('Who scored?')).toBeVisible()
  await expect(panel(page).getByText('The captain.')).toBeVisible()
  expect(
    calls.api.some(
      (c) =>
        c.startsWith('GET /api/chat/history?') &&
        c.includes('context_type=article') &&
        c.includes('entity_id=https%3A%2F%2Fexample.com%2Fderby')
    )
  ).toBe(true)

  await panel(page).getByRole('textbox', { name: 'Message' }).fill('And then?')
  await panel(page).getByRole('textbox', { name: 'Message' }).press('Enter')
  await expect(panel(page).getByText('It ended two–one.')).toBeVisible()

  const body = calls.chatBodies[0] as { history: unknown[] }
  expect(body.history).toHaveLength(2)
  // Continued in the stored session: no new one is created.
  expect(calls.api.some((c) => c === 'POST /api/chat/history')).toBe(false)
})

test('the summary scrolls with the conversation, as its beginning', async ({ page }) => {
  await mockApi(page, {
    storedFor: 'https://example.com/derby',
    stored: [
      {
        _id: 'session-9',
        messages: Array.from({ length: 40 }, (_, index) => ({
          role: index % 2 ? 'assistant' : 'user',
          content: `Message ${index + 1}`,
        })),
      },
    ],
  })
  await page.goto('/#/stream')
  await discuss(page, 'Derby Result').click()

  const summary = panel(page).getByText('Derby Result summary')
  const scroller = panel(page).locator('.chat-scroll')
  // One scrolling area holds both; only the conversation is the live log.
  await expect(scroller.getByText('Derby Result summary')).toHaveCount(1)
  await expect(panel(page).getByRole('log').getByText('Derby Result summary')).toHaveCount(0)

  // A stored conversation opens at its end: the summary is scrolled away.
  await expect(panel(page).getByText('Message 40', { exact: true })).toBeInViewport()
  await expect(summary).not.toBeInViewport()
  // The heading and the message field stay in place.
  await expect(panel(page).getByRole('heading', { name: 'Derby Result' })).toBeInViewport()
  await expect(panel(page).getByRole('textbox', { name: 'Message' })).toBeInViewport()

  await scroller.evaluate((element) => (element.scrollTop = 0))
  await expect(summary).toBeInViewport()

  // Another subject, without a conversation yet, starts from its own text.
  await discuss(page, 'Opera Premiere').click()
  const opera = column(page, 'Opera Premiere')
  await expect(opera.getByRole('log')).toHaveText('Ask about this article…')
  await expect(opera.getByText('Opera Premiere summary')).toBeInViewport()
  expect(await opera.locator('.chat-scroll').evaluate((element) => element.scrollTop)).toBe(0)
})

test('an event opens from its dot, and from the article that lists it', async ({ page }) => {
  await mockApi(page)
  await page.goto('/#/stream')
  await expect(page.getByRole('link', { name: 'Derby Result' })).toBeVisible()

  // One event on the article: its dot goes straight to the event.
  await page.getByRole('button', { name: 'Open the event of Derby Result' }).click()

  await expect(panel(page).getByRole('heading', { name: 'Derby aftermath' })).toBeVisible()
  await expect(panel(page).getByText('What followed the derby.')).toBeVisible()
  await expect(panel(page).getByText('2 articles')).toBeVisible()
  // An article of the stream is named; another is shown by its address.
  await expect(panel(page).getByRole('link', { name: 'Derby Result' })).toBeVisible()
  await expect(
    panel(page).getByRole('link', { name: 'https://elsewhere.example/report' })
  ).toBeVisible()
  await expect(page).toHaveURL(/open=issue:ev-1/)

  await closeIn(page, 'Derby aftermath').click()

  // Two events on the article: the dot opens the article, which lists both.
  await page.getByRole('button', { name: 'Open the event of Budget Vote' }).click()
  await expect(panel(page).getByRole('heading', { name: 'Budget Vote' })).toBeVisible()
  await expect(panel(page).getByRole('button', { name: 'Budget talks' })).toBeVisible()
  await expect(panel(page).getByRole('button', { name: 'Coalition row' })).toBeVisible()
  await closeIn(page, 'Budget Vote').click()

  // From an article to its trend, in a column beside it.
  await discuss(page, 'Derby Result').click()
  await panel(page).getByRole('button', { name: 'League finances' }).click()
  const trend = column(page, 'League finances')
  await expect(trend.getByRole('heading', { name: 'League finances' })).toBeVisible()
  await expect(trend.getByText('Trend', { exact: true })).toBeVisible()
  await expect(trend.getByText('No description yet.')).toBeVisible()
  // The trend's articles are those of the event it holds.
  await expect(trend.getByText('2 articles')).toBeVisible()
  await expect(trend.getByRole('link', { name: 'Derby Result' })).toBeVisible()
  await trend.getByRole('button', { name: 'Derby aftermath' }).click()
  await expect(column(page, 'Derby aftermath')).toBeVisible()
  await expect(page.locator('[data-subject]')).toHaveCount(3)
})

test('another subject opens beside the open one, and each closes by its own button', async ({
  page,
}) => {
  const calls = await mockApi(page)
  await page.setViewportSize({ width: 1600, height: 800 })
  await page.goto('/#/stream')
  await discuss(page, 'Derby Result').click()
  await column(page, 'Derby Result')
    .getByRole('textbox', { name: 'Message' })
    .fill('Half a thought')

  await discuss(page, 'Opera Premiere').click()

  // Both are open, the new one beside the old one, and the stream beside them.
  await expect(panel(page)).toHaveCount(2)
  await expect(closeIn(page, 'Opera Premiere')).toBeFocused()
  const derby = await column(page, 'Derby Result').boundingBox()
  const opera = await column(page, 'Opera Premiere').boundingBox()
  expect(opera!.x).toBeGreaterThanOrEqual(derby!.x + derby!.width)
  await expect(page.getByRole('link', { name: 'Budget Vote' })).toBeVisible()
  // The first column was not rebuilt: what was being written is still there.
  await expect(column(page, 'Derby Result').getByRole('textbox', { name: 'Message' })).toHaveValue(
    'Half a thought'
  )

  // A subject that is open is not opened twice; its column gets the focus.
  await discuss(page, 'Derby Result').click()
  await expect(panel(page)).toHaveCount(2)
  await expect(closeIn(page, 'Derby Result')).toBeFocused()

  // The address names both, so a reload or a shared link opens both.
  await page.reload()
  await expect(column(page, 'Derby Result')).toBeVisible()
  await expect(column(page, 'Opera Premiere')).toBeVisible()

  // Closing one leaves the other, and the focus goes to it.
  await closeIn(page, 'Derby Result').click()
  await expect(panel(page)).toHaveCount(1)
  await expect(closeIn(page, 'Opera Premiere')).toBeFocused()
  await closeIn(page, 'Opera Premiere').click()
  await expect(panel(page)).toHaveCount(0)
  await expect(page).not.toHaveURL(/open=/)
  expect(calls.stream).toBe(2)
})

test('each column holds its own conversation', async ({ page }) => {
  const calls = await mockApi(page)
  await page.setViewportSize({ width: 1600, height: 800 })
  await page.goto('/#/stream')
  await discuss(page, 'Derby Result').click()
  await discuss(page, 'Opera Premiere').click()

  await column(page, 'Derby Result').getByRole('textbox', { name: 'Message' }).fill('The derby?')
  await column(page, 'Derby Result').getByRole('button', { name: 'Send' }).click()

  await expect(column(page, 'Derby Result').getByText('It ended two–one.')).toBeVisible()
  await expect(column(page, 'Opera Premiere').getByRole('log')).toHaveText(
    'Ask about this article…'
  )
  const body = calls.chatBodies[0] as { context: Record<string, any> }
  expect(body.context.entity_id).toBe('https://example.com/derby')
})

test('columns that do not fit fold to tabs, and none is cut off', async ({ page }) => {
  await mockApi(page)
  await page.setViewportSize({ width: 1280, height: 800 })
  await page.goto('/#/stream')
  await discuss(page, 'Derby Result').click()
  await column(page, 'Derby Result')
    .getByRole('textbox', { name: 'Message' })
    .fill('Half a thought')
  await discuss(page, 'Opera Premiere').click()
  // Two fit beside the stream.
  await expect(panel(page)).toHaveCount(2)

  await discuss(page, 'Budget Vote').click()

  // The third takes the place of the one used longest ago, which is a tab.
  await expect(panel(page)).toHaveCount(2)
  await expect(column(page, 'Budget Vote')).toBeVisible()
  await expect(column(page, 'Opera Premiere')).toBeVisible()
  const tab = page.getByRole('button', { name: 'Show Derby Result' })
  await expect(tab).toBeVisible()
  // Nothing is cut off and nothing scrolls sideways.
  const stream = await page.locator('.stream-page').boundingBox()
  expect(stream!.width).toBeGreaterThanOrEqual(560)
  const last = await column(page, 'Budget Vote').boundingBox()
  expect(last!.x + last!.width).toBeLessThanOrEqual(1280)
  const sides = page.getByTestId('side-columns')
  expect(await sides.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true)
  // The tab stands where its column stood: before the other two.
  const tabBox = await tab.boundingBox()
  const opera = await column(page, 'Opera Premiere').boundingBox()
  expect(tabBox!.x).toBeLessThan(opera!.x)

  // The tab opens its column as it was left; another folds in its turn.
  await tab.click()
  await expect(column(page, 'Derby Result').getByRole('textbox', { name: 'Message' })).toHaveValue(
    'Half a thought'
  )
  await expect(closeIn(page, 'Derby Result')).toBeFocused()
  await expect(page.getByRole('button', { name: 'Show Opera Premiere' })).toBeVisible()
  await expect(panel(page)).toHaveCount(2)

  // A wider window has room for all three again.
  await page.setViewportSize({ width: 1700, height: 800 })
  await expect(panel(page)).toHaveCount(3)
  await expect(page.getByRole('button', { name: /^Show / })).toHaveCount(0)
})

test('on a narrow screen one column covers the stream, and the others are a tap away', async ({
  page,
}) => {
  await page.setViewportSize({ width: 412, height: 800 })
  await mockApi(page)
  await page.goto('/#/stream')
  await discuss(page, 'Derby Result').click()
  await expect(column(page, 'Derby Result')).toBeVisible()
  const bar = page.getByRole('navigation', { name: 'Open conversations' })

  // Back to the stream without closing the conversation, to open another.
  await bar.getByRole('button', { name: 'Stream' }).click()
  await expect(panel(page)).toHaveCount(0)
  // The focus is on what leads back, not on the hidden button.
  await expect(page.getByRole('button', { name: '1 conversation open' })).toBeFocused()
  await discuss(page, 'Opera Premiere').click()

  await expect(column(page, 'Opera Premiere')).toBeVisible()
  await expect(panel(page)).toHaveCount(1)
  // The open conversations are named above the one in front.
  await bar.getByRole('button', { name: 'Derby Result' }).click()
  await expect(column(page, 'Derby Result')).toBeVisible()
  await expect(panel(page)).toHaveCount(1)

  // Closing the one in front shows the other; nothing else closed.
  await closeIn(page, 'Derby Result').click()
  await expect(column(page, 'Opera Premiere')).toBeVisible()
  await bar.getByRole('button', { name: 'Stream' }).click()
  await page.getByRole('button', { name: '1 conversation open' }).click()
  await expect(column(page, 'Opera Premiere')).toBeVisible()
})

test('the subject is read from the URL, and Back and Escape close a column', async ({ page }) => {
  const calls = await mockApi(page)
  await page.goto('/#/stream?open=issue:ev-1')

  await expect(panel(page).getByRole('heading', { name: 'Derby aftermath' })).toBeVisible()

  await discuss(page, 'Opera Premiere').click()
  await expect(column(page, 'Opera Premiere')).toBeVisible()
  await expect(panel(page)).toHaveCount(2)

  // Back takes away the column opened last.
  await page.goBack()
  await expect(panel(page)).toHaveCount(1)
  await expect(closeIn(page, 'Derby aftermath')).toBeFocused()
  await expect(panel(page).getByRole('heading', { name: 'Derby aftermath' })).toBeVisible()
  expect(calls.api.some((c) => c === 'GET /api/issues/ev-1?expand=issues')).toBe(true)

  // Escape closes the column the focus is in, and only that one; with the
  // focus on the stream it closes none.
  await discuss(page, 'Opera Premiere').click()
  await expect(closeIn(page, 'Opera Premiere')).toBeFocused()
  await page.getByLabel('Search articles').focus()
  await page.keyboard.press('Escape')
  await expect(panel(page)).toHaveCount(2)
  await closeIn(page, 'Derby aftermath').focus()
  await page.keyboard.press('Escape')
  await expect(panel(page)).toHaveCount(1)
  await expect(column(page, 'Opera Premiere')).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(panel(page)).toHaveCount(0)
  expect(calls.stream).toBe(1)

  // A shared link to an article of the stream.
  await page.goto('/#/stream?open=article:https://example.com/opera')
  await expect(panel(page).getByRole('heading', { name: 'Opera Premiere' })).toBeVisible()
})

test('a missing issue says so', async ({ page }) => {
  await mockApi(page)
  await page.goto('/#/stream?open=issue:gone')

  await expect(panel(page).getByText('This event or trend no longer exists.')).toBeVisible()
})

test('without a login there is no column and no request beyond the stream', async ({ page }) => {
  const calls = await mockApi(page, { loggedIn: false })
  await page.goto('/#/stream?open=issue:ev-1')

  await expect(page.getByRole('link', { name: 'Derby Result' })).toBeVisible()
  await expect(panel(page)).toHaveCount(0)
  await expect(page.getByRole('button', { name: /^Discuss / })).toHaveCount(0)
  await expect(page.getByRole('button', { name: /^Open the event/ })).toHaveCount(0)
  expect(calls.api.filter((c) => !c.includes('/api/auth/'))).toEqual([])
})

test('on a narrow screen the column covers the stream and closes back to it', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 700 })
  await mockApi(page)
  await page.goto('/#/stream')
  await discuss(page, 'Derby Result').click()

  const box = await panel(page).boundingBox()
  expect(box?.x).toBe(0)
  expect(box?.width).toBe(390)

  await page.getByRole('button', { name: 'Close the side column' }).click()
  await expect(panel(page)).toHaveCount(0)
  await expect(page.getByRole('link', { name: 'Derby Result' })).toBeVisible()
})

test('in right-to-left text the column is on the left', async ({ page }) => {
  await mockApi(page)
  await page.goto('/#/stream')
  await page.evaluate(() => document.documentElement.setAttribute('dir', 'rtl'))
  await discuss(page, 'Derby Result').click()

  const column = await panel(page).boundingBox()
  const stream = await page.locator('.stream-page').boundingBox()
  expect(column!.x).toBeLessThan(stream!.x)
})

test('a member that is not a web address is shown as text, not as a link', async ({ page }) => {
  await mockApi(page)
  await page.goto('/#/stream?open=issue:ev-odd')

  await expect(panel(page).getByRole('heading', { name: 'Odd members' })).toBeVisible()
  await expect(panel(page).getByText('2 articles')).toBeVisible()
  await expect(panel(page).getByRole('link', { name: 'Derby Result' })).toBeVisible()
  await expect(panel(page).getByText('javascript:alert(1)')).toBeVisible()
  await expect(panel(page).getByRole('link', { name: /javascript/ })).toHaveCount(0)
})

test('closing the last column returns the focus to the row a column was last opened from', async ({
  page,
}) => {
  await mockApi(page)
  await page.goto('/#/stream')
  await discuss(page, 'Opera Premiere').click()
  await discuss(page, 'Derby Result').click()
  await expect(column(page, 'Derby Result')).toBeVisible()

  // Moving on from inside a column keeps the row.
  await column(page, 'Derby Result').getByRole('button', { name: 'League finances' }).click()
  await expect(column(page, 'League finances')).toBeVisible()

  for (const name of ['League finances', 'Derby Result', 'Opera Premiere']) {
    await closeIn(page, name).click()
  }

  await expect(panel(page)).toHaveCount(0)
  await expect(discuss(page, 'Derby Result')).toBeFocused()
})

test('Back returns the focus to the control that opened the column', async ({ page }) => {
  await mockApi(page)
  await page.goto('/#/stream')
  await discuss(page, 'Opera Premiere').click()
  await expect(page.getByRole('button', { name: 'Close the side column' })).toBeFocused()

  await page.goBack()

  await expect(panel(page)).toHaveCount(0)
  await expect(discuss(page, 'Opera Premiere')).toBeFocused()
})

test('a message sent before another subject was opened is answered in its own column', async ({
  page,
}) => {
  const calls = await mockApi(page)
  // Hold the session creation until the reader has opened another subject.
  let release: () => void = () => {}
  const held = new Promise<void>((resolve) => (release = resolve))
  await page.route('**/api/chat/history', async (route) => {
    if (route.request().method() !== 'POST') return route.fallback()
    await held
    return route.fulfill({ json: { _id: 'session-late', messages: [] } })
  })

  await page.goto('/#/stream')
  await discuss(page, 'Derby Result').click()
  await panel(page).getByRole('textbox', { name: 'Message' }).fill('About the derby')
  await panel(page).getByRole('button', { name: 'Send' }).click()

  await discuss(page, 'Opera Premiere').click()
  await expect(column(page, 'Opera Premiere')).toBeVisible()
  const created = page.waitForResponse(
    (response) =>
      response.url().endsWith('/api/chat/history') && response.request().method() === 'POST'
  )
  release()
  await created

  // The answer arrives where it was asked, and only there.
  await expect(column(page, 'Derby Result').getByText('It ended two–one.')).toBeVisible()
  await expect(column(page, 'Opera Premiere').getByRole('log')).toHaveText(
    'Ask about this article…'
  )
  expect(calls.chatBodies).toHaveLength(1)
  const body = calls.chatBodies[0] as { context: Record<string, any> }
  expect(body.context.entity_id).toBe('https://example.com/derby')
  await expect.poll(() => calls.saved.length).toBe(1)
})

test('an automatic event shows its sources on the flag and says it was grouped', async ({
  page,
}) => {
  await mockApi(page)
  await page.goto('/#/stream')
  await expect(page.getByRole('link', { name: 'Storm Warning' })).toBeVisible()

  // The flag carries the number of publishers; another event's flag has none.
  const flag = page.getByRole('button', {
    name: 'Open the event of Storm Warning, reported by 3 sources',
  })
  await expect(flag).toHaveText('3')
  await expect(page.getByRole('button', { name: 'Open the event of Derby Result' })).toHaveText('')

  // The popover says it was grouped automatically.
  await flag.hover()
  await expect(page.getByRole('tooltip')).toContainText(
    'Storm hits the coast · 3 sources · grouped automatically'
  )

  // The side column says so too, and that the grouping can be wrong.
  await flag.click()
  await expect(panel(page).getByRole('heading', { name: 'Storm hits the coast' })).toBeVisible()
  await expect(panel(page).getByTestId('automatic-event')).toHaveText(
    '3 sources · grouped automatically. The grouping can be wrong.'
  )
  await expect(panel(page).getByText('4 articles')).toBeVisible()

  // A hand-made event carries no such mark.
  await page.getByRole('button', { name: 'Open the event of Derby Result' }).click()
  await expect(column(page, 'Derby aftermath').getByText('What followed the derby.')).toBeVisible()
  await expect(column(page, 'Derby aftermath').getByTestId('automatic-event')).toHaveCount(0)
})

test('an automatic event in several languages says so on the flag and in the column', async ({
  page,
}) => {
  await mockApi(page)
  await page.goto('/#/stream')
  await expect(page.getByRole('link', { name: 'Flood Report' })).toBeVisible()

  // The flag has a ring and its label names the languages; the number is
  // still the publisher count.
  const flag = page.getByRole('button', {
    name: 'Open the event of Flood Report, reported by 2 sources in 2 languages',
  })
  await expect(flag).toHaveText('2')
  await expect(flag).toHaveClass(/dot-ring/)

  await flag.hover()
  await expect(page.getByRole('tooltip')).toContainText(
    'River floods the town · 2 sources · 2 languages · grouped automatically'
  )

  // The column counts the languages from the Issue's own list.
  await flag.click()
  await expect(panel(page).getByRole('heading', { name: 'River floods the town' })).toBeVisible()
  await expect(panel(page).getByTestId('automatic-event')).toHaveText(
    '2 sources · 2 languages · grouped automatically. The grouping can be wrong.'
  )

  // An Event without a list has no ring and names no languages.
  const plain = page.getByRole('button', {
    name: 'Open the event of Storm Warning, reported by 3 sources',
  })
  await expect(plain).not.toHaveClass(/dot-ring/)
})

test('an automatic trend lists its events in time, newest first', async ({ page }) => {
  await mockApi(page)
  await page.goto('/#/stream?open=issue:tr-auto')

  await expect(panel(page).getByRole('heading', { name: 'Storms of the autumn' })).toBeVisible()
  await expect(panel(page).getByTestId('automatic-trend')).toContainText('3 events')
  await expect(panel(page).getByTestId('automatic-trend')).toContainText(
    'linked automatically. The linking can be wrong.'
  )

  const entries = panel(page).getByTestId('trend-timeline').getByRole('listitem')
  await expect(entries).toHaveCount(3)
  await expect(entries.nth(0)).toContainText('Storm hits the coast')
  await expect(entries.nth(0)).toContainText('3 sources · 2 languages')
  await expect(entries.nth(1)).toContainText('Ferries cancelled')
  await expect(entries.nth(1)).toContainText('2 sources · articles expired')
  await expect(entries.nth(2)).toContainText('First storm of the season')
  await expect(entries.nth(2)).toContainText('No longer kept')
  await expect(entries.nth(0).locator('time')).toHaveAttribute(
    'datetime',
    '2026-12-01T08:00:00.000Z'
  )

  // An event that no longer exists is named, not opened.
  await expect(entries.nth(2).getByRole('button')).toHaveCount(0)
  // The others open in the same column.
  await entries.nth(0).getByRole('button', { name: 'Storm hits the coast' }).click()
  await expect(panel(page).getByRole('heading', { name: 'Storm hits the coast' })).toBeVisible()
  await expect(page).toHaveURL(/open=issue:ev-auto/)
})

test('an event names the trends that hold it, and opens them', async ({ page }) => {
  await mockApi(page)
  await page.goto('/#/stream?open=issue:ev-in-trends')

  const parents = panel(page).getByTestId('parent-issues')
  await expect(parents.getByRole('button')).toHaveCount(2)
  await parents.getByRole('button', { name: 'Storms of the autumn' }).click()
  await expect(panel(page).getByRole('heading', { name: 'Storms of the autumn' })).toBeVisible()
  await expect(panel(page).getByTestId('trend-timeline')).toBeVisible()
})

test('on a narrow screen a column opened by its address is named once it has loaded', async ({
  page,
}) => {
  await page.setViewportSize({ width: 412, height: 800 })
  await mockApi(page)
  // Neither is named by an article of the stream.
  await page.goto('/#/stream?open=issue:ev-odd&open=issue:tr-auto')

  const bar = page.getByRole('navigation', { name: 'Open conversations' })
  await expect(bar.getByRole('button', { name: 'Odd members' })).toBeVisible()
  await expect(bar.getByRole('button', { name: 'Event or trend' })).toHaveCount(0)
})

test('an address that names more subjects than the limit opens the last of them', async ({
  page,
}) => {
  const calls = await mockApi(page)
  const many = Array.from({ length: 40 }, (_, index) => `open=issue:none-${index}`).join('&')
  await page.goto(`/#/stream?${many}`)

  await expect(page.locator('[data-subject]')).toHaveCount(12)
  await expect(page.locator('[data-subject="issue:none-39"]')).toBeVisible()
  // One column and eleven tabs: the stream gives way, and nothing scrolls sideways.
  await expect(page.getByRole('button', { name: /^Show / })).toHaveCount(11)
  const sides = page.getByTestId('side-columns')
  expect(await sides.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true)
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(1280)
  expect(calls.api.filter((c) => c.startsWith('GET /api/issues/'))).toHaveLength(12)
})
