import { expect, test } from './fixtures'

const backend = `http://127.0.0.1:${process.env.AUTO_MAS_E2E_BACKEND_PORT ?? 36174}`

test.describe('@account-heading-scroll', () => {
  for (const [type, editor] of [
    ['General', 'general'],
    ['SRC', 'plugin/SRC'],
  ]) {
    test(`keeps the ${type} account name in view while scrolling`, async ({ app, page }) => {
      const post = async (path: string, data: object) => {
        const response = await page.request.post(`${backend}${path}`, { data })
        const body = await response.json()
        expect(body.code, body.message).toBe(200)
        return body
      }
      const { scriptId } = await post('/api/scripts/add', { type })
      try {
        const { userId } = await post('/api/scripts/user/add', { scriptId })
        const accountName = `${type} scroll test`
        await post('/api/scripts/user/update', {
          scriptId,
          userId,
          data: { Info: { Name: accountName } },
        })
        await page.setViewportSize({ width: 1000, height: 520 })
        await app.goto(`/scripts/${scriptId}/users/${userId}/edit/${editor}`)
        const heading = page.getByRole('heading', { name: accountName, exact: true })
        await expect(heading).toBeVisible()
        const content = page.locator('.content-area')
        await content.evaluate(element => {
          element.scrollTop = element.scrollHeight
        })
        await expect.poll(() => content.evaluate(element => element.scrollTop)).toBeGreaterThan(0)
        await expect(heading).toBeInViewport()
      } finally {
        await app.goto('/scripts')
        await post('/api/scripts/delete', { scriptId })
      }
    })
  }
})
