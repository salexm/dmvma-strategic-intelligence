import { expect, test as base, type Page } from '@playwright/test'

export type DemoRole = 'viewer' | 'reviewer'

/** Every test also fails on an error in the browser console. */
export const test = base.extend<{ strictConsole: undefined }>({
  strictConsole: [
    async ({ page }, use) => {
      const errors: string[] = []
      page.on('pageerror', (error) => errors.push(error.message))
      page.on('console', (message) => {
        // The browser logs every refused request; the tests check those answers themselves.
        if (message.type() === 'error' && !message.text().startsWith('Failed to load resource'))
          errors.push(message.text())
      })
      await use(undefined)
      expect(errors).toEqual([])
    },
    { auto: true },
  ],
})

export async function open(page: Page, path: string, role: DemoRole = 'viewer') {
  await page.addInitScript((r) => {
    if (!sessionStorage.getItem('demo-role')) sessionStorage.setItem('demo-role', r)
  }, role)
  await page.goto(path)
  await settled(page)
}

/** Nothing is loading any more. */
export async function settled(page: Page) {
  await expect(page.locator('main h1')).toBeVisible()
  await page.waitForFunction(() => !document.querySelector('.animate-pulse, [aria-busy]'))
}

export const PAGES: [name: string, role: DemoRole, path: string][] = [
  ['overview-viewer', 'viewer', '/'],
  ['overview-reviewer', 'reviewer', '/'],
  ['organizations', 'viewer', '/organizations'],
  ['organization', 'viewer', '/organizations/2'],
  ['benchmark-matrix', 'viewer', '/benchmarking'],
  ['benchmark-practices', 'viewer', '/benchmarking?view=practices'],
  ['benchmark-topics', 'viewer', '/benchmarking?view=topics'],
  ['recommendations', 'viewer', '/recommendations'],
  ['recommendations-drafts', 'reviewer', '/recommendations?show=all'],
  ['recommendation', 'viewer', '/recommendations/1'],
  ['recommendation-review', 'reviewer', '/recommendations/3'],
  ['plan', 'viewer', '/recommendations?view=plan'],
  ['review', 'reviewer', '/review'],
  ['review-finding', 'reviewer', '/review/1'],
  ['operations', 'reviewer', '/operations'],
]

/** The server allows one reset every few seconds, so this keeps trying. */
export async function reset(page: Page) {
  const status = page.locator('header').getByRole('status')
  await expect(async () => {
    await page.getByRole('button', { name: 'Reset demo' }).click()
    await expect(status).toHaveText('Demo data restored.', { timeout: 2_000 })
  }).toPass({ timeout: 45_000 })
  await settled(page)
}
