import { expect, test } from './fixtures'

const backend = 'http://127.0.0.1:' + (process.env.AUTO_MAS_E2E_BACKEND_PORT ?? '36174')

test('@general-share leaves only after cancelling the pending authorization', async ({
  app,
  page,
}) => {
  const created = await page.request.post(backend + '/api/scripts/add', {
    data: { type: 'General' },
  })
  const { scriptId } = await created.json()
  const requests: string[] = []
  const auth = '/api/plugin/general_adapter/share/auth/'
  await page.route('**' + auth + '*', async route => {
    const action = new URL(route.request().url()).pathname.slice(auth.length)
    requests.push(action)
    await route.fulfill({
      json:
        action === 'start'
          ? { status: 'pending', userCode: 'DEMO', interval: 60 }
          : { status: 'idle' },
    })
  })
  try {
    await app.goto('/scripts/' + scriptId + '/edit/general')
    await page.getByRole('button', { name: /Share this configuration/ }).click()
    await page.getByRole('button', { name: 'Sign in to config center' }).click()
    await expect(page.getByText('DEMO', { exact: true })).toBeVisible()
    const cancel = page.waitForResponse(response => response.url().endsWith(auth + 'cancel'))
    await page.evaluate(() => {
      window.location.hash = '#/scripts'
    })
    expect((await cancel).status()).toBe(200)
    await expect(page.getByRole('button', { name: /New managed script$/ })).toBeVisible()
    expect(requests).toEqual(['status', 'start', 'cancel'])
  } finally {
    await app.goto('/scripts')
    await page.request.post(backend + '/api/scripts/delete', { data: { scriptId } })
  }
})
