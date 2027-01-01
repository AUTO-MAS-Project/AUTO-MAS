import { expect, test } from './general-fixture'

const backend = 'http://127.0.0.1:' + (process.env.AUTO_MAS_E2E_BACKEND_PORT ?? '36174')

test('@general-share pending login survives switching pages and an update keeps its file ID', async ({
  app,
  page,
}) => {
  const created = await page.request.post(backend + '/api/scripts/add', {
    data: { type: 'General' },
  })
  const { scriptId } = await created.json()
  const actions: string[] = []
  let status = 'idle'
  const file = { fileId: 47, displayName: 'Shared example', latestVersionNo: 3 }
  await page.route('**/api/share/auth/*', async route => {
    const action = route.request().url().split('/').pop()!
    actions.push(action)
    if (action === 'start') status = 'pending'
    if (action === 'cancel' || action === 'logout') status = 'idle'
    await route.fulfill({
      json: {
        code: 200,
        authStatus: status,
        ...(status === 'pending'
          ? { userCode: 'DEMO', verificationUri: backend, interval: 1 }
          : {}),
        ...(status === 'authorized'
          ? { username: 'demo', displayName: 'Demo User', expiresIn: 1200 }
          : {}),
      },
    })
  })
  await page.route('**/api/share/files/categories', route =>
    route.fulfill({ json: { code: 200, categories: { example: 'Example templates' } } })
  )
  await page.route('**/api/share/files/mine', route =>
    route.fulfill({
      json: {
        code: 200,
        total: 1,
        items: [
          { ...file, categoryKey: 'example', publishedVersionNo: 2, latestReviewStatus: 'pending' },
        ],
      },
    })
  )
  await page.route('**/api/share/files/versions', route =>
    route.fulfill({
      json: {
        code: 200,
        items: [
          {
            versionNo: 3,
            reviewStatus: 'rejected',
            changeNote: 'Changed tasks',
            reviewComment: 'Please add details',
          },
        ],
      },
    })
  )
  await page.route('**/api/plugin/general_adapter/share/mine', route =>
    route.fulfill({ json: { items: [file], total: 1 } })
  )
  await page.route('**/api/plugin/general_adapter/share/upload', route =>
    route.fulfill({ json: { ok: true } })
  )
  const openShare = async () => {
    await app.goto('/scripts/' + scriptId + '/edit/general')
    await page.getByRole('button', { name: /Share this configuration/ }).click()
  }
  try {
    await openShare()
    await page.getByRole('button', { name: 'Sign in to AUTO-MAS Data Center' }).click()
    await expect(page.getByText('DEMO', { exact: true })).toBeVisible()
    await app.goto('/settings?tab=data-center')
    await expect(page.getByText('DEMO', { exact: true })).toBeVisible()
    status = 'authorized'
    await expect(page.getByText(file.displayName, { exact: true })).toBeVisible()
    await page.getByRole('button', { name: 'Version history' }).click()
    await expect(page.getByText('Please add details')).toBeVisible()
    await page.keyboard.press('Escape')
    await app.goto('/theme-store')
    await expect(page.locator('.store-account-name').first()).toContainText('Demo User')
    await openShare()
    await expect(page.getByText(/Demo User/).first()).toBeVisible()
    await page.getByText('Update existing resource', { exact: true }).click()
    await page.locator('.upload-form .ant-select').click()
    await page.getByText('Shared example · v3', { exact: true }).last().click()
    await page.locator('.upload-form textarea').fill('New tasks')
    const request = page.waitForRequest('**/api/plugin/general_adapter/share/upload')
    await page.getByRole('button', { name: 'Submit new version' }).click()
    expect((await request).postDataJSON()).toMatchObject({
      username: 'demo',
      configName: file.displayName,
      fileId: file.fileId,
      changeNote: 'New tasks',
    })
    await app.goto('/settings?tab=data-center')
    await page.getByRole('button', { name: 'Sign out', exact: true }).click()
    await expect(page.getByText(file.displayName)).toHaveCount(0)
    expect(actions.filter(action => action !== 'status')).toEqual(['start', 'logout'])
  } finally {
    await app.goto('/scripts')
    await page.request.post(backend + '/api/scripts/delete', { data: { scriptId } })
  }
})
