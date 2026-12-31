import { expect, test } from './fixtures'

test('@account-heading-scroll keeps the General account name above game binding', async ({
  app,
  page,
}) => {
  const backend = `http://127.0.0.1:${process.env.AUTO_MAS_E2E_BACKEND_PORT ?? 36174}`
  const post = async (path: string, data: object) => {
    const response = await page.request.post(`${backend}${path}`, { data })
    const body = await response.json()
    expect(body.code, body.message).toBe(200)
    return body
  }
  const { scriptId } = await post('/api/scripts/add', { type: 'General' })
  try {
    await post('/api/scripts/update', { scriptId, data: { game_options: { enabled: true } } })
    const { userId } = await post('/api/scripts/user/add', { scriptId })
    const accountName = 'General scroll test'
    await post('/api/scripts/user/update', {
      scriptId,
      userId,
      data: { info: { name: accountName }, game: { game_id: '-', device_id: '-' } },
    })

    await page.setViewportSize({ width: 700, height: 250 })
    await app.goto(`/scripts/${scriptId}/users/${userId}/edit/general`)
    const heading = page.getByRole('heading', { name: accountName, exact: true })
    await expect(heading).toBeVisible()
    const content = page.locator('.config-edit-shell__surface')
    const fields = content.locator('.game-binding-card').getByRole('combobox')
    await expect(fields).toHaveCount(2)
    await expect(fields.first()).toBeEnabled()

    // 游戏绑定在表单之后。若标题只在表单内吸顶，到页底时会被表单末端带走。
    await content.evaluate(el => {
      el.scrollTop = el.scrollHeight / 2
    })
    await expect(heading).toBeInViewport({ ratio: 1 })
    const top = await heading.evaluate(el => el.getBoundingClientRect().top)
    await content.evaluate(el => {
      el.scrollTop = el.scrollHeight
    })
    await expect.poll(() => content.evaluate(el => el.scrollTop)).toBeGreaterThan(0)
    await expect
      .poll(() =>
        content.evaluate(el => Math.abs(el.scrollHeight - el.clientHeight - el.scrollTop))
      )
      .toBeLessThanOrEqual(1)
    await fields.first().scrollIntoViewIfNeeded()
    await expect(fields.first()).toBeInViewport()
    await expect(heading).toBeInViewport({ ratio: 1 })
    expect(
      Math.abs((await heading.evaluate(el => el.getBoundingClientRect().top)) - top)
    ).toBeLessThanOrEqual(1)
  } finally {
    await app.goto('/scripts')
    await post('/api/scripts/delete', { scriptId })
  }
})
