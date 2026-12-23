import { open, PAGES, test } from './helpers'

// SCREENSHOTS=../docs/images README_ONLY=1 renews the pictures in the README.
const folder = process.env.SCREENSHOTS ?? 'test-results'
const readme = ['overview-viewer', 'benchmark-matrix', 'recommendation', 'review-finding']

for (const [name, role, path] of PAGES) {
  test(name, async ({ page }, info) => {
    if (process.env.README_ONLY) {
      test.skip(info.project.name !== 'desktop' || !readme.includes(name))
      await page.setViewportSize({ width: 1280, height: 860 })
    }
    await open(page, path, role)
    const file = process.env.README_ONLY ? name : `${name}-${info.project.name}`
    await page.screenshot({ path: `${folder}/${file}.png`, fullPage: !process.env.README_ONLY })
  })
}
