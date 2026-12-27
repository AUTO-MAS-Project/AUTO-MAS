import { expect, test } from './fixtures'

for (const close of ['single', 'batch']) {
  test(`@scheduler an automatic run restores its queue and survives pending ${close} close`, async ({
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
      const tabs = page.locator('.scheduler-tabs [role="tab"]')
      const selected = page.locator('.scheduler-tabs [role="tab"][aria-selected="true"] .tab-title')
      const original = await selected.innerText()
      if (close === 'batch') {
        await page.locator('.scheduler-tabs .tab-add-btn').click()
        await page.locator('.scheduler-tabs .tab-remove-btn').click()
      } else {
        await page.locator('.scheduler-tabs .ant-tabs-tab-remove').click()
      }
      const confirm = page
        .locator('.ant-modal-confirm:visible')
        .getByRole('button', { name: 'Close it' })
      await expect(confirm).toBeVisible()
      const nextTaskId = '09dd65a9-b3bf-4eba-ace5-045491299990'
      await page.evaluate(
        async ({ targetId, taskId }) => {
          const module = '/src/services/websocket/subscriptions.ts'
          const { dispatchMessage } = await import(module)
          dispatchMessage({
            id: 'TaskManager',
            type: 'task.created',
            data: {
              taskId,
              targetId,
              mode: 'AutoProxy',
              trigger: 'cycle',
              scripts: [],
            },
          })
        },
        { targetId: queueId, taskId: nextTaskId }
      )
      await expect(control.getByRole('button', { name: /Stop/ })).toBeVisible()
      await confirm.click()
      await expect(confirm).toBeHidden()
      if (close === 'batch') await expect(page.getByText('Closed 1 consoles')).toBeVisible()
      await expect(control.getByRole('button', { name: /Stop/ })).toBeVisible()
      await expect(tabs).toHaveCount(2)
      await expect(selected).toHaveText(original)
      let stopped: string | undefined
      await page.route('**/api/dispatch/stop', route => {
        if (route.request().method() === 'OPTIONS') return route.continue()
        stopped = route.request().postDataJSON().taskId
        return route.fulfill({ json: { code: 200 } })
      })
      await control.getByRole('button', { name: /Stop/ }).click()
      await expect.poll(() => stopped).toBe(nextTaskId)
    } finally {
      await page.request.post(`${backend}/api/queue/delete`, { data: { queueId } })
    }
  })
}
