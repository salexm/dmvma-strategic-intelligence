import { expect } from '@playwright/test'
import { open, reset, settled, test } from './helpers'

const PUBLISHED = 'Start a small circle for past participants'

test('reviews are off by default in the public demo', async ({ page }) => {
  test.skip(!process.env.DEMO_READ_ONLY, 'needs a demo started without --reviews')
  await open(page, '/review/1', 'reviewer')
  await expect(page.getByText('This demo is read-only')).toBeVisible()
  await expect(page.getByRole('radio', { name: 'Approve' })).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Reset demo' })).toHaveCount(0)
})

test.describe('with reviews on', () => {
  test.skip(Boolean(process.env.DEMO_READ_ONLY), 'needs a demo started with --reviews')

  test.describe.configure({ timeout: 120_000 }) // waits for the reset pause

  test.beforeEach(async ({ page }) => {
    await open(page, '/', 'reviewer')
    await reset(page)
  })

  test('filter the queue, approve a finding, go on to the next', async ({ page }) => {
    await page.getByRole('link', { name: /^\d+ findings$/ }).click()
    await settled(page)
    await page.locator('a[href^="/review/"]').first().click()
    await settled(page)
    await expect(page.locator('mark').first()).toBeVisible()
    const first = page.url()
    const approve = page.getByRole('radio', { name: 'Approve' })
    if (await approve.isDisabled()) {
      await page.getByRole('radio', { name: 'Reject' }).check()
      await page.getByLabel('Reason').selectOption('Outdated')
      await page.getByRole('button', { name: 'Save rejection' }).click()
    } else {
      await approve.check()
      await page.getByRole('button', { name: 'Save approval' }).click()
    }
    await expect(page.getByText('Decision saved')).toBeVisible()
    await expect(page.getByText('demo.reviewer@example.org').first()).toBeVisible()
    await page.getByRole('button', { name: 'Next finding' }).click()
    await expect(page).not.toHaveURL(first)
    await expect(page).toHaveURL(/status=pending/)
  })

  test('rejecting a source withdraws the recommendation until the demo is reset', async ({ page }) => {
    await page.goto('/recommendations/1')
    await settled(page)
    await expect(page.getByRole('heading', { level: 1 })).toHaveText(PUBLISHED)
    const source = await page.locator('li[id^="source-"]').first().getAttribute('id')
    await page.goto(`/review/${source?.replace('source-', '')}`)
    await settled(page)
    await expect(page.getByText('Rejecting this finding makes these out of date.')).toBeVisible()
    await page.getByRole('radio', { name: 'Reject' }).check()
    await page.getByLabel('Reason').selectOption('The source does not say this')
    await page.getByRole('button', { name: 'Save rejection' }).click()
    await expect(page.getByText('viewers cannot see')).toContainText(PUBLISHED)

    await page.goto('/recommendations/1')
    await settled(page)
    await expect(page.getByText('Its evidence is out of date, so viewers cannot see it')).toBeVisible()
    await expect(page.getByRole('radio', { name: 'Approve' })).toBeDisabled()

    await page.getByLabel('Explore as').selectOption('viewer')
    await expect(page.getByRole('alert')).toContainText('Not found')
    await page.goto('/recommendations')
    await settled(page)
    await expect(page.locator('article')).toHaveCount(2)

    await page.getByLabel('Explore as').selectOption('reviewer')
    await reset(page)
    await expect(page.locator('article')).toHaveCount(3)
  })

  test('approving a draft publishes it, and says that this is advice only', async ({ page }) => {
    await page.goto('/recommendations/3')
    await settled(page)
    await expect(page.getByText('It is not a decision to carry it out').first()).toBeVisible()
    await page.getByRole('radio', { name: 'Approve' }).check()
    await page.getByRole('button', { name: 'Save approval' }).click()
    await expect(page.getByText('demo.reviewer@example.org').first()).toBeVisible()
    await page.goto('/recommendations')
    await settled(page)
    await expect(page.locator('article')).toHaveCount(4)
    await reset(page)
    await expect(page.locator('article')).toHaveCount(3)
  })
})
