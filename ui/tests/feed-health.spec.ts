import { test, expect, type Page } from '@playwright/test'

// Feed health in Settings > Feeds (#416): when a feed last brought an article and last
// fetched, a mark on a feed silent for 30 days or whose last fetch failed, and a sort by
// last article.

const DAY = 24 * 60 * 60 * 1000
const iso = (msAgo: number) => new Date(Date.now() - msAgo).toISOString()

const feeds = [
  {
    _id: 'busy',
    url: 'https://busy.example/rss',
    title: 'Busy',
    category: 'general',
    added_at: iso(100 * DAY),
    last_article_at: iso(2 * 60 * 60 * 1000),
    last_success_at: iso(5 * 60 * 1000),
  },
  {
    _id: 'quiet',
    url: 'https://quiet.example/rss',
    title: 'Quiet',
    category: 'general',
    added_at: iso(100 * DAY),
    last_article_at: null,
    last_success_at: iso(10 * 60 * 1000),
  },
  {
    _id: 'broken',
    url: 'https://broken.example/rss',
    title: 'Broken',
    category: 'general',
    added_at: iso(100 * DAY),
    last_article_at: iso(40 * DAY),
    last_fetch_problem: 'unparseable',
  },
  {
    // Fetched before #416: no last_success_at, a last_fetch_at without an error.
    _id: 'older',
    url: 'https://older.example/rss',
    title: 'Older',
    category: 'general',
    added_at: iso(100 * DAY),
    last_article_at: iso(3 * 60 * 60 * 1000),
    last_fetch_at: iso(20 * 60 * 1000),
  },
  {
    _id: 'new',
    url: 'https://new.example/rss',
    title: 'New',
    category: 'general',
    added_at: iso(1 * DAY),
    last_article_at: null,
  },
]

const openFeeds = async (page: Page) => {
  await page.addInitScript(() => window.localStorage.setItem('token', 'test-token'))
  await page.route('**/api/**', async (route) => {
    const url = new URL(route.request().url())
    if (url.pathname === '/api/auth/me') {
      return route.fulfill({ json: { id: 'u1', email: 'admin@localhost.local', role: 'admin' } })
    }
    if (url.pathname === '/api/feeds') return route.fulfill({ json: feeds })
    return route.fulfill({ json: [] })
  })
  await page.goto('/#/settings')
  await page.getByRole('button', { name: 'Feeds', exact: true }).click()
}

const row = (page: Page, title: string) => page.locator('.feed-item').filter({ hasText: title })

test('each feed shows its last article and last fetch, and the marks', async ({ page }) => {
  await openFeeds(page)

  await expect(row(page, 'Busy')).toContainText('Last article 2 h ago')
  await expect(row(page, 'Busy')).toContainText('Fetched 5 min ago')
  await expect(row(page, 'Busy').locator('.health-badge')).toHaveCount(0)

  await expect(row(page, 'Quiet')).toContainText('Last article never')
  await expect(row(page, 'Quiet')).toContainText('Silent 30+ days')

  await expect(row(page, 'Broken')).toContainText('Silent 30+ days')
  await expect(row(page, 'Broken')).toContainText('Last fetch was not a feed')

  await expect(row(page, 'Older')).toContainText('Fetched 20 min ago')

  // Added yesterday: not silent yet.
  await expect(row(page, 'New').locator('.health-badge')).toHaveCount(0)
})

test('the list sorts by last article, oldest first', async ({ page }) => {
  await openFeeds(page)
  const names = page.locator('.feed-item .feed-name')
  await expect(names).toHaveText(['Busy', 'Quiet', 'Broken', 'Older', 'New'])

  await page.getByLabel('Sort feeds').selectOption('last-article')

  await expect(names).toHaveText(['Quiet', 'New', 'Broken', 'Older', 'Busy'])
})
