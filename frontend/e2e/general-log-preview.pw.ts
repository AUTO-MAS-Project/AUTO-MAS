import { expect, test } from './general-fixture'

const backend = 'http://127.0.0.1:' + (process.env.AUTO_MAS_E2E_BACKEND_PORT ?? '36174')

test('@general-log-preview reads selected files locally and sends only explicit debug input', async ({
  app,
  page,
}) => {
  const post = async (path: string, data: object) => {
    const response = await page.request.post(backend + path, { data })
    const body = await response.json()
    expect(body.code, body.message).toBe(200)
    return body
  }
  const { scriptId } = await post('/api/scripts/add', { type: 'General' })
  try {
    await post('/api/scripts/update', {
      scriptId,
      data: {
        script: {
          push_log_enabled: true,
          push_log_patterns: JSON.stringify([{ type: 'split', match: 'sample-end' }]),
        },
      },
    })
    await app.goto('/scripts/' + scriptId + '/edit/general')
    const requests: string[] = []
    page.on('request', request => {
      if (request.url().includes('log-preview') || request.postData()?.includes('sample-'))
        requests.push(request.url())
    })
    const rows = [
      'sample-start',
      ...Array.from({ length: 501 }, (_, i) => 'row ' + i),
      'sample-end',
    ]
    const selectFile = async (button: ReturnType<typeof page.getByRole>) => {
      const chooser = page.waitForEvent('filechooser')
      await button.click()
      await (
        await chooser
      ).setFiles({
        name: 'test.log',
        mimeType: 'text/plain',
        buffer: Buffer.from(rows.join('\r\n')),
      })
    }
    await page.getByText('Visual selection', { exact: true }).click()
    await selectFile(page.locator('.log-preview-header').getByRole('button'))
    const head = page.locator('.log-preview-area')
    await expect(head).toContainText('sample-start')
    await expect(head).not.toContainText('sample-end')
    await page.getByRole('button', { name: 'Debug', exact: true }).first().click()
    const dialog = page.getByRole('dialog')
    await selectFile(dialog.getByRole('button', { name: 'Choose log file' }))
    const tail = dialog.locator('textarea.debug-textarea')
    await expect(tail).toHaveValue(rows.slice(-500).join('\n'))
    expect(requests).toEqual([])
    const debug = page.waitForResponse(res =>
      res.url().endsWith('/api/plugin/general_adapter/debug-pattern')
    )
    await dialog.locator('.debug-actions').getByRole('button', { name: /Debug/ }).click()
    const response = await debug
    expect(response.ok()).toBe(true)
    expect(
      (await response.json()).results.filter((line: { hit: boolean }) => line.hit)
    ).toHaveLength(1)
    expect(requests).toEqual([response.url()])
  } finally {
    await app.goto('/scripts')
    await post('/api/scripts/delete', { scriptId })
  }
})
