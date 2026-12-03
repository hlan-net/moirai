import { test, expect } from '@playwright/test'

// #444: a 429 on the stream is said on the page, and the background check
// waits as long as Retry-After asks before it tries again.

const rssXml = `<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>Moirai Aggregated Stream</title>
    <link>http://localhost</link>
    <description>Aggregated stream</description>
    <item>
      <title>First RSS Article</title>
      <link>https://example.com/articles/first</link>
      <description>First summary</description>
      <pubDate>Mon, 01 Jan 2024 10:00:00 +0000</pubDate>
      <guid isPermaLink="true">https://example.com/articles/first</guid>
      <source><title>Example Feed</title></source>
    </item>
  </channel>
</rss>`

// The page's clock starts here, so an HTTP date can name a time ten minutes on.
const START = new Date('2026-01-01T12:00:00Z')
const retryAfterHeaders = [
  { form: 'seconds', value: '600' },
  { form: 'an HTTP date', value: new Date(START.getTime() + 600_000).toUTCString() },
]

for (const { form, value } of retryAfterHeaders) {
  test(`a 429 shows a notice and delays the next poll by Retry-After as ${form}`, async ({
    page,
  }) => {
    await page.clock.install({ time: START })
    let calls = 0
    let refuse = false
    await page.route('**/api/stream.rss*', async (route) => {
      calls += 1
      if (refuse) {
        await route.fulfill({ status: 429, headers: { 'Retry-After': value }, body: '' })
        return
      }
      await route.fulfill({ status: 200, contentType: 'application/rss+xml', body: rssXml })
    })

    await page.goto('/#/stream')
    await expect(page.getByRole('link', { name: 'First RSS Article' })).toBeVisible()
    const notice = page.getByRole('status').filter({ hasText: 'could not be refreshed' })
    await expect(notice).toHaveCount(0)

    refuse = true
    await page.getByRole('button', { name: /Refresh/ }).click()
    await expect(notice).toContainText('too many requests')
    // The articles already shown stay.
    await expect(page.getByRole('link', { name: 'First RSS Article' })).toBeVisible()

    // Two polls' worth of time inside the ten minutes asked: no request.
    const refused = calls
    await page.clock.runFor(5 * 60 * 1000)
    expect(calls).toBe(refused)

    // Past the wait the check resumes, and a good answer clears the notice.
    refuse = false
    // The next two-minute tick after the ten minutes asked.
    await page.clock.runFor(8 * 60 * 1000)
    await expect.poll(() => calls).toBeGreaterThan(refused)
    await expect(notice).toHaveCount(0)
  })
}
