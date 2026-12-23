import AxeBuilder from '@axe-core/playwright'
import { expect } from '@playwright/test'
import { open, PAGES, settled, test } from './helpers'

for (const [name, role, path] of PAGES) {
  test(`${name}: accessible, and fits the screen`, async ({ page }) => {
    await open(page, path, role)
    const { violations } = await new AxeBuilder({ page })
      .withTags(['wcag2a', 'wcag2aa', 'wcag21aa', 'wcag22aa', 'best-practice'])
      .analyze()
    expect(violations.map((v) => `${v.id}: ${v.nodes[0]?.html}`)).toEqual([])
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)
    expect(overflow).toBeLessThanOrEqual(0)
    await expect(page).toHaveTitle(/ · Strategic Intelligence demo$/)
    await expect(page.getByText('Every organization, finding, number')).toBeVisible()
  })
}

test('the menu leads to every page and focus follows', async ({ page, isMobile }) => {
  await open(page, '/', 'reviewer')
  for (const [link, title] of [
    ['Organizations', 'Organizations'],
    ['Benchmarking', 'Benchmarking'],
    ['Recommendations', 'Recommendations'],
    ['Evidence review', 'Evidence review'],
    ['Research operations', 'Research operations'],
    ['Overview', 'Overview'],
  ] as const) {
    if (isMobile) await page.getByRole('button', { name: 'Menu' }).click()
    await page.getByRole('navigation', { name: 'Main' }).getByRole('link', { name: link }).click()
    const heading = page.getByRole('heading', { level: 1, name: title })
    await expect(heading).toBeFocused()
    if (isMobile) await expect(page.getByRole('dialog')).toBeHidden()
  }
})

test('every chart can be read as a table', async ({ page }) => {
  await open(page, '/benchmarking?view=topics')
  await page.getByRole('button', { name: 'Show as table' }).click()
  const table = page.getByRole('table', { name: 'Organizations with approved evidence, per topic' })
  await expect(table.getByRole('row')).toHaveCount(9)
  await page.getByRole('button', { name: 'Show as chart' }).click()
  await expect(table).toBeHidden()
})

test('the overview leads to the matching filtered list', async ({ page }) => {
  await open(page, '/')
  const row = page.getByRole('link', { name: /^Not researched/ })
  const count = await row.locator('.font-semibold').textContent()
  await row.click()
  await settled(page)
  await expect(page).toHaveURL(/research=not_researched/)
  await expect(page.getByRole('status').filter({ hasText: `${count} organizations` })).toBeVisible()
})

test('organization filters work together and survive a reload and Back', async ({ page }) => {
  await open(page, '/organizations')
  await page.getByLabel('Relevance', { exact: true }).selectOption('Low relevance')
  await expect(page).toHaveURL(/relevance=low_relevance/)
  await page.getByLabel('Research', { exact: true }).selectOption('Not researched')
  await settled(page)
  await expect(page.locator('main').getByText('Low relevance').locator('visible=true').last()).toBeVisible()
  const summary = page.getByRole('navigation', { name: 'Pages' }).getByRole('status')
  const text = (await summary.textContent()) ?? ''
  await page.reload()
  await expect(summary).toHaveText(text)
  await page.goBack()
  await expect(page.getByLabel('Research', { exact: true })).toHaveValue('')
  await expect(page.getByLabel('Relevance', { exact: true })).toHaveValue('low_relevance')
})

test('a matrix cell shows its evidence, and closes with Escape', async ({ page }) => {
  await open(page, '/benchmarking')
  const cell = page.getByRole('button', { name: /Theatre Guild, Artist development: Current/ })
  await cell.click()
  const drawer = page.getByRole('dialog')
  await expect(drawer.getByRole('heading', { name: 'Evidence', exact: true })).toBeVisible()
  await expect(drawer.getByRole('link', { name: /example\.org/ }).first()).toHaveAttribute(
    'href',
    /^https:\/\//,
  )
  await page.keyboard.press('Escape')
  await expect(drawer).toBeHidden()
  await expect(page).not.toHaveURL(/cell=/)
  await expect(cell).toBeFocused()
})

test('who is missing from the matrix, and why', async ({ page }) => {
  await open(page, '/benchmarking')
  await expect(page.getByText('not because of a low rating')).toBeVisible()
  await page.getByRole('link', { name: /needing research by hand/ }).click()
  await expect(page).toHaveURL(/research=manual_research/)
})

test('a citation jumps to its source, which leads to the organization', async ({ page }) => {
  await open(page, '/recommendations')
  await page.locator('article').getByRole('link', { name: 'Start a small circle' }).click()
  await settled(page)
  await page.getByRole('link', { name: 'Source 1', exact: true }).first().click()
  const source = page.locator('li:target')
  await expect(source).toBeInViewport()
  await source.getByRole('link').first().click()
  await settled(page)
  await expect(page).toHaveURL(/\/organizations\/\d+$/)
})

test('a viewer sees no drafts and cannot reach reviewer pages or data', async ({ page }) => {
  await open(page, '/recommendations?show=all')
  await expect(page.locator('article')).toHaveCount(3)
  await expect(page.getByText('Waiting for review')).toHaveCount(0)
  await open(page, '/recommendations/3') // a draft
  await expect(page.getByRole('alert')).toContainText('Not found')
  await open(page, '/review')
  await expect(page.getByText('This page is for reviewers')).toBeVisible()
  // The same through the API, without the dashboard.
  const api = 'http://127.0.0.1:8001/api/v1'
  const { access_token } = (await (
    await page.request.post(`${api}/demo/session`, { data: { role: 'viewer' } })
  ).json()) as { access_token: string }
  const headers = { Authorization: `Bearer ${access_token}` }
  for (const [path, status] of [
    ['/review/findings', 403],
    ['/research/usage', 403],
    ['/roadmap?scope=draft', 403],
    ['/recommendations/3', 404], // does not even confirm that a draft exists
  ] as const) {
    const answer = await page.request.get(api + path, { headers })
    expect([path, answer.status()]).toEqual([path, status])
  }
  const drafts = await page.request.get(`${api}/recommendations?published=false`, { headers })
  expect(await drafts.json()).toEqual([])
  const admin = await page.request.post(`${api}/demo/session`, { data: { role: 'admin' } })
  expect(admin.status()).toBe(422)
})
