import { expect, test } from './fixtures'

function requestGate() {
  let release!: () => void
  const pending = new Promise<void>(resolve => {
    release = resolve
  })
  return { pending, release }
}

test('托管编辑器保存开关及回读期间可以继续输入', async ({ app, page }) => {
  const id = 'field-save-check'
  const values = { enabled: false, label: 'initial' }
  await page.route('**/api/scripts/types', route =>
    route.fulfill({ json: { code: 200, types: ['Demo15'] } })
  )
  const write = requestGate()
  const read = requestGate()
  let writing = false
  let reading = false
  await page.route('**/api/scripts/get', async route => {
    if (route.request().postDataJSON()?.scriptId !== id) return route.fallback()
    if (values.enabled) {
      reading = true
      await read.pending
    }
    await route.fulfill({
      json: {
        code: 200,
        index: [],
        editor: { configUid: id },
        data: {
          [id]: {
            test: values,
            ui: {
              hints: {
                test: [
                  { field: 'enabled', component: 'switch', editable: true },
                  { field: 'label', component: 'input', editable: true },
                ],
              },
            },
          },
        },
      },
    })
  })
  await page.route('**/api/scripts/update', async route => {
    const body = route.request().postDataJSON()
    if (body.scriptId !== id) return route.fallback()
    writing = true
    await write.pending
    Object.assign(values, body.data.test)
    await route.fulfill({ json: { code: 200 } })
  })
  try {
    await app.goto('/scripts/' + id + '/edit/plugin/Demo15')
    const toggle = page.locator('.declarative-control--switch button')
    const input = page.locator('.declarative-control input')
    await toggle.click()
    await expect.poll(() => writing).toBe(true)
    await input.fill('second')
    await expect(input).toBeFocused()
    write.release()
    await expect.poll(() => reading).toBe(true)
    await expect(input).toBeFocused()
    await expect(input).toBeEnabled()
    await input.press('End')
    await input.press('!')
    await input.blur()
    read.release()
    await expect.poll(() => values).toEqual({ enabled: true, label: 'second!' })
    await page.reload()
    await expect(input).toHaveValue('second!')
  } finally {
    write.release()
    read.release()
  }
})
