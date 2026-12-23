import { open, PAGES, test } from './helpers'

const folder = process.env.SCREENSHOTS ?? 'test-results'
for (const [name, role, path] of PAGES) {
  test(name, async ({ page }, info) => {
    await open(page, path, role)
    await page.screenshot({ path: `${folder}/${name}-${info.project.name}.png`, fullPage: true })
  })
}
