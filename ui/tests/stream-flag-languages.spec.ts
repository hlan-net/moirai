import { test, expect, type Page } from '@playwright/test'

// An automatic Event whose articles are in several languages has a ring
// around its numbered flag (#469). The number stays the publisher count, and
// an Event in one language, or one stored before the languages were listed,
// looks as before.

const item = (title: string, slug: string, eventAttrs: string) => `
    <item>
      <title>${title}</title>
      <link>https://example.com/articles/${slug}</link>
      <description>Summary of ${title}.</description>
      <pubDate>Mon, 01 Jan 2024 10:00:00 +0000</pubDate>
      <guid isPermaLink="true">https://example.com/articles/${slug}</guid>
      <category domain="event" moirai:id="ev-${slug}" moirai:origin="event_group" ${eventAttrs}>Event of ${title}</category>
      <source><title>Example Feed</title></source>
    </item>`

const rssXml = `<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:moirai="https://github.com/hlan-net/moirai/ns/rss">
  <channel>
    <title>Moirai Aggregated Stream</title>
    <link>http://localhost</link>
    <description>Aggregated stream</description>
    ${item('Storm in two languages', 'two', 'moirai:sources="3" moirai:languages="2"')}
    ${item('Vote in one language', 'one', 'moirai:sources="4" moirai:languages="1"')}
    ${item('Derby without a list', 'none', 'moirai:sources="2"')}
  </channel>
</rss>`

const flagOf = (page: Page, title: string) =>
  page.locator('.stream-item', { hasText: title }).locator('.compact-tags .dot-count')

test('the flag of an Event in several languages has a ring', async ({ page }) => {
  await page.route('**/api/stream.rss*', async (route) => {
    await route.fulfill({ status: 200, contentType: 'application/rss+xml', body: rssXml })
  })

  await page.goto('/#/stream')
  await expect(page.getByRole('link', { name: 'Storm in two languages' })).toBeVisible()

  const ringed = flagOf(page, 'Storm in two languages')
  await expect(ringed).toHaveText('3')
  await expect(ringed).toHaveClass(/dot-ring/)
  await expect(ringed).toHaveCSS('outline-style', 'solid')
  // The ring does not change the flag's size, so the rows still line up.
  expect((await ringed.boundingBox())?.height).toBe(16)

  for (const [title, count] of [
    ['Vote in one language', '4'],
    ['Derby without a list', '2'],
  ]) {
    const plain = flagOf(page, title)
    await expect(plain).toHaveText(count)
    await expect(plain).not.toHaveClass(/dot-ring/)
    await expect(plain).toHaveCSS('outline-style', 'none')
  }

  await page.locator('.stream-list, .stream-container').first().screenshot({
    path: 'test-results/flag-languages.png',
  })
})
