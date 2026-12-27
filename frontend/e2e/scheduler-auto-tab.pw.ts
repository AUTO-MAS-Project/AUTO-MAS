import { expect, test } from './fixtures'

test('@scheduler an automatic run restores its selected queue after reconnect', async ({
  app,
  page,
}) => {
  const backend = `http://127.0.0.1:${process.env.AUTO_MAS_E2E_BACKEND_PORT ?? 36174}`
  const created = await page.request.post(`${backend}/api/queue/add`, { data: {} })
  const { queueId } = await created.json()
  expect(queueId).toBeTruthy()
  const name = 'Scheduled queue for rerun'
  const renamed = await page.request.post(`${backend}/api/queue/update`, {
    data: { queueId, data: { Info: { Name: name } } },
  })
  expect((await renamed.json()).code).toBe(200)

  const taskId = '09dd65a9-b3bf-4eba-ace5-045491299989'
  const runInfo = { name, mode: 'AutoProxy', status: 'running', trigger: 'timed' }
  let running = true
  await page.route('**/api/dispatch/runtime-snapshot', route =>
    route.fulfill({
      json: {
        tasks: running
          ? [
              {
                taskId,
                targetId: queueId,
                mode: 'AutoProxy',
                trigger: 'timed',
                task: { info: runInfo },
              },
            ]
          : [],
      },
    })
  )
  try {
    await app.goto('/scheduler')
    const control = page.locator('.task-control:visible')
    await expect(control.getByRole('button', { name: /Stop/ })).toBeVisible()
    running = false
    await page.evaluate(
      async ({ taskId, runInfo }) => {
        const module = '/src/services/websocket/subscriptions.ts'
        const { dispatchMessage } = await import(module)
        dispatchMessage({
          id: taskId,
          type: 'task.completed',
          data: {
            outcome: 'success',
            result: 'Success!',
            task: { info: { ...runInfo, status: 'success' } },
          },
        })
      },
      { taskId, runInfo }
    )
    await expect(control.locator('.ant-select-selection-item').first()).toContainText(name)
  } finally {
    await page.request.post(`${backend}/api/queue/delete`, { data: { queueId } })
  }
})

test('@scheduler recurring timed runs reuse one console tab', async ({ app, page }) => {
  await page.route('**/api/queue/get', route =>
    route.fulfill({
      json: {
        code: 200,
        index: [{ uid: 'test-queue' }],
        data: { 'test-queue': { Info: { Name: 'Test reused queue' } } },
      },
    })
  )
  await page.route('**/api/queue/item/get', route =>
    route.fulfill({ json: { code: 200, index: [], data: {} } })
  )
  await app.goto('/scheduler')
  const tabs = page.locator('.scheduler-tabs .ant-tabs-nav [role="tab"]')
  const active = page.locator('.scheduler-tabs .ant-tabs-nav [role="tab"][aria-selected="true"]')
  const log = page.locator('.log-panel:visible .monaco-editor .view-lines')
  await expect(tabs).toHaveCount(1)

  const run = (ids: number[]) =>
    page.evaluate(async ids => {
      const module = '/src/services/websocket/subscriptions.ts'
      const { dispatchMessage } = await import(module)
      for (const id of ids) {
        const taskId = `test-timed-reuse-${id}`
        const info = {
          mode: 'AutoProxy',
          trigger: 'timed',
          name: 'Test reused queue',
          status: 'success',
        }
        dispatchMessage({
          id: 'TaskManager',
          type: 'task.created',
          data: {
            taskId,
            targetId: 'test-queue',
            mode: info.mode,
            trigger: info.trigger,
            taskName: info.name,
            scripts: [],
          },
        })
        dispatchMessage({
          id: taskId,
          type: 'task.log.updated',
          data: { log: `Result of run #${id}.`, seq: 1, firstLine: 1, append: false },
        })
        dispatchMessage({
          id: taskId,
          type: 'task.completed',
          data: { outcome: 'success', result: `Result of run #${id}.`, task: { info } },
        })
      }
    }, ids)

  await run([1])
  await expect(tabs).toHaveCount(2)
  const reused = await active.getAttribute('aria-controls')
  expect(reused).toBeTruthy()
  await expect(log).toContainText('Result of run #1.')

  await run(Array.from({ length: 24 }, (_, i) => i + 2))
  await expect(tabs).toHaveCount(2)
  await expect(active).toHaveAttribute('aria-controls', reused!)
  await expect(log).toContainText('Result of run #25.')
  await expect(log).not.toContainText('Result of run #1.')
})
