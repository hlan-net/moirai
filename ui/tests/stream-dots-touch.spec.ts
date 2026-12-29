import { test, expect, type Page } from '@playwright/test'

// The dots of a row on a phone: a logged-in user's event and trend dots are
// buttons, and stay the size of the others; a finger has no hover, so a tap
// on the dots opens their details, where an event or a trend opens.
test.use({ viewport: { width: 412, height: 915 }, hasTouch: true })

const NS = 'https://github.com/hlan-net/moirai/ns/rss'

const STREAM = `<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:moirai="${NS}">
  <channel>
    <title>Moirai Aggregated Stream</title>
    <link>http://localhost</link>
    <description>Aggregated stream</description>
    <item>
      <title>Storm Warning</title>
      <link>https://example.com/storm</link>
      <description>Storm summary</description>
      <pubDate>Mon, 01 Jan 2024 10:00:00 +0000</pubDate>
      <guid isPermaLink="true">https://example.com/storm</guid>
      <category domain="priority">high</category>
      <category domain="topic">weather</category>
      <category domain="event" moirai:id="ev-auto" moirai:origin="event_group" moirai:sources="3">Storm hits the coast</category>
      <category domain="trend" moirai:id="tr-1">Wild weather</category>
      <source><title>Example Feed</title></source>
    </item>
    <item>
      <title>Opera Premiere</title>
      <link>https://example.com/opera</link>
      <description>Opera summary</description>
      <pubDate>Mon, 01 Jan 2024 09:00:00 +0000</pubDate>
      <guid isPermaLink="true">https://example.com/opera</guid>
      <category domain="priority">medium</category>
      <source><title>Example Feed</title></source>
    </item>
  </channel>
</rss>`

const mockApi = async (page: Page, loggedIn = true) => {
  if (loggedIn) {
    await page.addInitScript(() => window.localStorage.setItem('token', 'test-token'))
  }
  await page.route('**/api/**', async (route) => {
    const url = new URL(route.request().url())
    if (url.pathname === '/api/stream.rss') {
      return route.fulfill({ status: 200, contentType: 'application/rss+xml', body: STREAM })
    }
    if (url.pathname === '/api/auth/me') {
      return loggedIn
        ? route.fulfill({ json: { id: 'u1', email: 'user@localhost.local', role: 'user' } })
        : route.fulfill({ status: 401, json: { message: 'Unauthorized' } })
    }
    if (url.pathname === '/api/issues/tr-1') {
      return route.fulfill({
        json: { _id: 'tr-1', title: 'Wild weather', kind: 'trend', status: 'active', members: [] },
      })
    }
    if (url.pathname === '/api/chat/history') return route.fulfill({ json: [] })
    return route.fulfill({ json: {} })
  })
}

const dotsOf = (page: Page, title: string) =>
  page.locator('.stream-item', { hasText: title }).locator('.compact-tags')

test('on a phone the dots that are buttons are as large as the others', async ({ page }) => {
  await mockApi(page)
  await page.goto('/#/stream')
  await expect(page.getByRole('link', { name: 'Storm Warning' })).toBeVisible()

  const dots = dotsOf(page, 'Storm Warning').locator('.dot-tag')
  await expect(dots).toHaveCount(3)
  const boxes = await dots.evaluateAll((elements) =>
    elements.map((el) => {
      const { width, height } = el.getBoundingClientRect()
      return { width, height, numbered: el.classList.contains('dot-count') }
    })
  )
  for (const box of boxes) {
    expect(box.height).toBe(16)
    if (box.numbered) expect(box.width).toBeLessThan(30)
    else expect(box.width).toBe(16)
  }
})

test('a tap on the dots opens their details, and a trend opens from there', async ({ page }) => {
  await mockApi(page)
  await page.goto('/#/stream')
  await expect(page.getByRole('link', { name: 'Storm Warning' })).toBeVisible()

  const popover = page.getByRole('tooltip')
  const panel = page.getByRole('complementary')

  // A tap on a dot that is a button, too: the details, not the side column.
  await page.getByRole('button', { name: /Open the trend of Storm Warning/ }).tap()
  await expect(popover).toBeVisible()
  await expect(popover).toContainText('High priority')
  await expect(popover).toContainText('weather')
  await expect(popover.getByRole('button', { name: /Storm hits the coast/ })).toBeVisible()
  await expect(panel).toHaveCount(0)

  // They stay until a tap elsewhere.
  await page.getByRole('heading', { name: 'Aggregated Stream' }).tap()
  await expect(popover).toHaveCount(0)

  // A second tap on the same dots closes them; another row's replaces them.
  await dotsOf(page, 'Storm Warning').locator('.priority-high-dot').tap()
  await expect(popover).toBeVisible()
  await dotsOf(page, 'Storm Warning').locator('.priority-high-dot').tap()
  await expect(popover).toHaveCount(0)
  await dotsOf(page, 'Storm Warning').locator('.priority-high-dot').tap()
  await dotsOf(page, 'Opera Premiere').tap()
  await expect(popover).toContainText('Medium priority')
  await expect(popover).not.toContainText('High priority')

  await dotsOf(page, 'Storm Warning').locator('.priority-high-dot').tap()
  await popover.getByRole('button', { name: 'Wild weather' }).tap()
  await expect(popover).toHaveCount(0)
  await expect(panel.getByRole('heading', { name: 'Wild weather' })).toBeVisible()
  await expect(page).toHaveURL(/open=issue:tr-1/)
})

test('an anonymous reader sees the details by a tap, without buttons', async ({ page }) => {
  await mockApi(page, false)
  await page.goto('/#/stream')
  await expect(page.getByRole('link', { name: 'Storm Warning' })).toBeVisible()

  await dotsOf(page, 'Storm Warning').tap()
  const popover = page.getByRole('tooltip')
  await expect(popover).toContainText('Wild weather')
  await expect(popover.getByRole('button')).toHaveCount(0)
})

test('with a mouse a dot still opens its trend', async ({ page }) => {
  await mockApi(page)
  await page.goto('/#/stream')
  await expect(page.getByRole('link', { name: 'Storm Warning' })).toBeVisible()

  await page.getByRole('button', { name: /Open the trend of Storm Warning/ }).click()
  await expect(
    page.getByRole('complementary').getByRole('heading', { name: 'Wild weather' })
  ).toBeVisible()
})

test('Enter on the focused dots keeps the details open, and Escape closes them', async ({
  page,
}) => {
  await mockApi(page)
  await page.goto('/#/stream')
  await expect(page.getByRole('link', { name: 'Storm Warning' })).toBeVisible()

  const popover = page.getByRole('tooltip')
  await dotsOf(page, 'Storm Warning').focus()
  await page.keyboard.press('Enter')
  await expect(popover.getByRole('button', { name: 'Wild weather' })).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(popover).toHaveCount(0)
})

test('leaving the page with the details open leaves no listener behind', async ({ page }) => {
  await mockApi(page)
  await page.goto('/#/stream')
  await expect(page.getByRole('link', { name: 'Storm Warning' })).toBeVisible()

  await dotsOf(page, 'Storm Warning').focus()
  await page.keyboard.press('Enter')
  await expect(page.getByRole('tooltip')).toBeVisible()

  await page.evaluate(() => {
    window.location.hash = '#/settings'
  })
  await expect(page.getByRole('link', { name: 'Storm Warning' })).toHaveCount(0)

  // The open details took Escape for themselves; nothing does after them.
  const prevented = await page.evaluate(() => {
    const event = new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true })
    document.body.dispatchEvent(event)
    return event.defaultPrevented
  })
  expect(prevented).toBe(false)
})
