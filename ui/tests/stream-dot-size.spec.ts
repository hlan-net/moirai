import { test, expect } from '@playwright/test'

// A row with an annotation dot and an automatic Event's numbered flag: every
// dot in the row is as large as the flag, so the row lines up.
const rssXml = `<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:moirai="https://github.com/hlan-net/moirai/ns/rss">
  <channel>
    <title>Moirai Aggregated Stream</title>
    <link>http://localhost</link>
    <description>Aggregated stream</description>
    <item>
      <title>Storm Warning</title>
      <link>https://example.com/articles/storm</link>
      <description>Storm summary</description>
      <pubDate>Mon, 01 Jan 2024 10:00:00 +0000</pubDate>
      <guid isPermaLink="true">https://example.com/articles/storm</guid>
      <category domain="priority">high</category>
      <category domain="trend">Weather</category>
      <category domain="event" moirai:id="ev-auto" moirai:origin="event_group" moirai:sources="3">Storm hits the coast</category>
      <source><title>Example Feed</title></source>
    </item>
  </channel>
</rss>`

test('every dot in a row is as large as the numbered flag', async ({ page }) => {
  await page.route('**/api/stream.rss*', async (route) => {
    await route.fulfill({ status: 200, contentType: 'application/rss+xml', body: rssXml })
  })

  await page.goto('/#/stream')
  await expect(page.getByRole('link', { name: 'Storm Warning' })).toBeVisible()

  const dots = page.locator('.compact-tags .dot-tag')
  await expect(dots).toHaveCount(3)
  const boxes = await dots.evaluateAll((elements) =>
    elements.map((el) => {
      const { width, height } = el.getBoundingClientRect()
      return { width, height, numbered: el.classList.contains('dot-count') }
    })
  )
  for (const box of boxes) {
    expect(box.height).toBe(16)
    if (!box.numbered) expect(box.width).toBe(16)
  }
  expect(boxes.filter((box) => box.numbered)).toHaveLength(1)
  await page.locator('.compact-tags').screenshot({ path: 'test-results/dot-size.png' })
})
