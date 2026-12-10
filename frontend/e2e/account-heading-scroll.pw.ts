import { expect, test } from './fixtures'

const backend = `http://127.0.0.1:${process.env.AUTO_MAS_E2E_BACKEND_PORT ?? 36174}`

test.describe('@account-heading-scroll', () => {
  for (const [type, editor] of [
    ['General', 'general'],
    ['SRC', 'plugin/SRC'],
  ]) {
    test(`keeps the ${type} account name visible after scrolling to the bottom`, async ({
      app,
      page,
    }) => {
      const post = async (path: string, data: object) => {
        const response = await page.request.post(`${backend}${path}`, { data })
        const body = await response.json()
        expect(body.code, body.message).toBe(200)
        return body
      }
      const { scriptId } = await post('/api/scripts/add', { type })
      try {
        if (type === 'General') {
          await post('/api/scripts/update', { scriptId, data: { Game: { Enabled: true } } })
        }
        const { userId } = await post('/api/scripts/user/add', { scriptId })
        const accountName = `${type} scroll test`
        await post('/api/scripts/user/update', {
          scriptId,
          userId,
          data: { Info: { Name: accountName } },
        })
        await page.setViewportSize(
          type === 'General' ? { width: 700, height: 250 } : { width: 1000, height: 520 }
        )
        await app.goto(`/scripts/${scriptId}/users/${userId}/edit/${editor}`)
        const heading = page.getByRole('heading', { name: accountName, exact: true })
        await expect(heading).toBeVisible()
        const content = page.locator('.content-area')
        if (type === 'General') {
          const binding = content.locator('.game-binding-card')
          const override = binding.getByRole('switch')
          await expect(override).toBeEnabled()
          await override.click()
          await expect(override).toBeChecked()
          await expect(binding.getByRole('combobox')).toHaveCount(2)
        }

        await content.evaluate(element => {
          element.scrollTop = element.scrollHeight
        })
        await expect.poll(() => content.evaluate(element => element.scrollTop)).toBeGreaterThan(0)
        await expect
          .poll(() =>
            content.evaluate(element =>
              Math.abs(element.scrollHeight - element.clientHeight - element.scrollTop)
            )
          )
          .toBeLessThanOrEqual(1)
        if (type === 'General') {
          await expect
            .poll(() =>
              heading.evaluate(element => {
                const header = element.closest('.app-account-editor-heading')!
                const scroller = element.closest('.content-area')!
                const contentTop =
                  scroller.getBoundingClientRect().top +
                  scroller.clientTop +
                  parseFloat(getComputedStyle(scroller).paddingTop)
                return Math.abs(header.getBoundingClientRect().top - contentTop)
              })
            )
            .toBeLessThanOrEqual(1)
        }
        await expect(heading).toBeInViewport({ ratio: 1 })
      } finally {
        await app.goto('/scripts')
        await post('/api/scripts/delete', { scriptId })
      }
    })
  }
})
