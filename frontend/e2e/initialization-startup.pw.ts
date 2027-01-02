import type { ElectronAPI, InstallStageResult } from '../src/core/types/electron'
import type { StartupPlan } from '../electron/services/runtime/pluginConflictReport'
import { expect, test } from './fixtures'

type InitializationProgress = Parameters<ElectronAPI['onInitializationProgress']>[0]

declare global {
  interface Window {
    resumePlanProbe: { request: () => void; answers: { id: string; accepted: boolean }[] }
    initializationStartupProbe: {
      progress: InitializationProgress
      finish: (result: InstallStageResult) => void
    }
  }
}

test.describe('@init main-process startup status', () => {
  for (const outcome of ['success', 'failure'] as const) {
    test(`shows starting while the backend is pending, then handles ${outcome}`, async ({
      app,
      page,
    }) => {
      await page.addInitScript(() => {
        Object.defineProperty(window, '__AUTO_MAS_BROWSER_DEV_MODE__', {
          get: () => false,
          set: () => undefined,
        })
        let progressListener: InitializationProgress | undefined
        let ready = false
        let finish!: (result: InstallStageResult) => void
        const startup = new Promise<InstallStageResult>(resolve => {
          finish = result => {
            ready = result.success
            resolve(result)
          }
        })
        window.initializationStartupProbe = {
          progress: value => progressListener?.(value),
          finish: result => finish(result),
        }
        let bridge: ElectronAPI | undefined
        Object.defineProperty(window, 'electronAPI', {
          configurable: true,
          get: () => bridge,
          set: (base: ElectronAPI) => {
            bridge = {
              ...base,
              getRuntimeLaunchMode: async () => ({ mode: 'managed', source: 'default' }),
              getRuntimeInitContext: async () => ({ mode: 'managed', fallbackLogPath: '' }),
              desktopStartupStatus: async () => ({
                runtimeMode: 'managed',
                flowKind: 'update',
                fullInitialization: true,
                state: 'running',
                progress: [
                  {
                    stage: 'dependency',
                    stageIndex: 6,
                    totalStages: 7,
                    progress: 0,
                    status: 'started',
                    message: 'Checking startup environment',
                  },
                ],
              }),
              waitDesktopStartup: () => startup,
              onInitializationProgress: callback => {
                progressListener = callback
              },
              removeInitializationProgressListener: () => {
                progressListener = undefined
              },
              backendStart: () => startup,
              backendStatus: async () => ({ isRunning: ready, runtimeSupervised: true }),
              checkRuntimeBinaryUpdate: async () => ({ status: 'skipped' }),
            }
          },
        })
      })

      await app.goto('/initialization')
      await expect(page.locator('.launch-title')).toHaveText('Checking startup environment')
      await page.evaluate(() => {
        window.initializationStartupProbe.progress({
          stage: 'dependency',
          stageIndex: 6,
          totalStages: 7,
          progress: 100,
          status: 'completed',
          message: '运行环境准备完成',
        })
        window.initializationStartupProbe.progress({
          stage: 'backend',
          stageIndex: 7,
          totalStages: 7,
          progress: 0,
          status: 'started',
          message: '正在启动后端服务...',
        })
      })
      await expect(page.locator('.launch-title')).toHaveText('Starting')
      await expect(page).toHaveURL(/#\/initialization$/)
      await page.locator('.launch-language .ant-select').click()
      await page
        .locator('.ant-select-dropdown:visible')
        .getByText('简体中文', { exact: true })
        .click()
      await expect(page.locator('.launch-title')).toHaveText('正在启动')
      await app.evidence(`backend-starting-${outcome}`)

      await page.evaluate(outcome => {
        window.initializationStartupProbe.finish(
          outcome === 'success'
            ? { success: true }
            : {
                success: false,
                failedStage: 'backend',
                error: 'Backend startup failed for test',
                retryable: true,
              }
        )
      }, outcome)
      if (outcome === 'success') {
        await expect(page).toHaveURL(/#\/home$/)
      } else {
        await expect(
          page.getByText('Backend startup failed for test', { exact: true })
        ).toBeVisible()
        await expect(page.getByRole('button', { name: /^重\s*试$/ })).toBeVisible()
      }
    })
  }
})

test.describe('@init managed recovery late confirmation', () => {
  for (const scenario of ['approval', 'rejection', 'keep editing', 'failed save'] as const) {
    test(`handles a recovery plan after ${scenario}`, async ({ app, page }) => {
      await page.addInitScript(() => {
        Object.defineProperty(window, '__AUTO_MAS_BROWSER_DEV_MODE__', {
          get: () => false,
          set: () => undefined,
        })
        const plan: StartupPlan = {
          operationId: 'resume-plan-fixture',
          appVersion: 'v5.10.0-beta.5',
          choices: [
            {
              pluginName: 'test_plugin',
              packageName: 'auto-mas-test',
              displayName: 'Synthetic plugin',
              installedVersion: '1.0.0',
              effectiveSpecifier: null,
              requiresDist: [],
              dependents: [],
              affectedData: { scripts: 0, plans: 0, games: 0 },
            },
          ],
          changes: {
            explicitUninstalls: ['test_plugin'],
            uninstalls: ['test_plugin'],
            resolved: [],
          },
        }
        let state: 'running' | 'ready' | 'failed' = 'ready'
        let finish!: (result: InstallStageResult) => void
        const recovery = new Promise<InstallStageResult>(resolve => {
          finish = resolve
        })
        const startupResult = async () => (state === 'ready' ? { success: true } : recovery)
        let attention: ((operationId: string) => void) | undefined
        const answers: { id: string; accepted: boolean }[] = []
        window.resumePlanProbe = {
          request: () => {
            state = 'running'
            attention?.(plan.operationId)
          },
          answers,
        }
        let bridge: ElectronAPI | undefined
        Object.defineProperty(window, 'electronAPI', {
          configurable: true,
          get: () => bridge,
          set: (base: ElectronAPI) => {
            bridge = {
              ...base,
              getRuntimeLaunchMode: async () => ({ mode: 'managed', source: 'default' }),
              getRuntimeInitContext: async () => ({ mode: 'managed', fallbackLogPath: '' }),
              desktopStartupStatus: async () => ({
                runtimeMode: 'managed',
                flowKind: state === 'ready' ? 'startup' : 'update',
                fullInitialization: state !== 'ready',
                state,
                progress:
                  state === 'running'
                    ? [
                        {
                          stage: 'dependency',
                          stageIndex: 6,
                          totalStages: 7,
                          progress: 0,
                          status: 'running',
                          message: '',
                          startupPlan: plan,
                        },
                      ]
                    : [],
              }),
              waitDesktopStartup: startupResult,
              backendStatus: async () => ({
                isRunning: state === 'ready',
                runtimeSupervised: true,
              }),
              backendStart: startupResult,
              onInitializationProgress: () => {},
              removeInitializationProgressListener: () => {},
              onDesktopStartupPlanRequired: listener => {
                attention = listener
                return () => {
                  attention = undefined
                }
              },
              respondStartupPlan: async (id, accepted) => {
                answers.push({ id, accepted })
                state = accepted ? 'ready' : 'failed'
                finish(
                  accepted
                    ? { success: true }
                    : {
                        success: false,
                        failedStage: 'backend',
                        code: 'OPERATION_CANCELLED',
                        error: 'Cancelled',
                        retryable: true,
                      }
                )
              },
            }
          },
        })
      })
      await app.goto('/home')
      await expect(page.getByRole('button', { name: 'Edit layout' })).toBeVisible()
      const field = page.locator('.plugin-settings-content input')
      const hasDraft = scenario !== 'rejection'
      const stay = scenario === 'keep editing' || scenario === 'failed save'
      if (hasDraft) {
        const recordId = '47b17e9c-e285-4ef7-9002-676643210333'
        await page.route('**/api/plugin_registry/get?*', route =>
          route.fulfill({
            json: {
              code: 200,
              data: {
                [recordId]: { info: { plugin_name: 'fixture' } },
              },
            },
          })
        )
        await page.route('**/api/plugin_config/get?*', route =>
          route.fulfill({
            json: {
              code: 200,
              data: {
                uid: '47b17e9c-e285-4ef7-9002-676643210444',
                setup: { notes: 'old' },
                ui: {
                  hints: { setup: [{ field: 'notes', component: 'input', editable: true }] },
                  tables: [],
                },
              },
            },
          })
        )
        if (scenario === 'failed save') {
          await page.route('**/api/plugin_config/update?*', route =>
            route.abort('connectionrefused')
          )
        }
        await app.goto(`/plugins/${recordId}/settings`)
        await field.fill('unsaved')
        await field.blur()
        await expect(page.getByRole('button', { name: 'Save', exact: true })).toBeVisible()
      }
      await page.evaluate(() => window.resumePlanProbe.request())
      const answers = () => page.evaluate(() => window.resumePlanProbe.answers)
      if (hasDraft) {
        await expect(page.getByText('You have unsaved changes', { exact: true })).toBeVisible()
        expect(await answers()).toEqual([])
        if (stay) {
          const name = scenario === 'failed save' ? 'Save and leave' : 'Keep editing'
          await page.getByRole('button', { name }).click()
          await expect.poll(answers).toEqual([{ id: 'resume-plan-fixture', accepted: false }])
          await expect(field).toHaveValue('unsaved')
          const back = page.getByRole('button', { name: 'Back to initialization' })
          await expect(back).toBeInViewport({ ratio: 1 })
          await app.evidence(`managed-recovery-draft-${scenario.replace(' ', '-')}`)
          await back.click()
        }
        await page.getByRole('button', { name: 'Discard and leave' }).click()
      }
      await expect(page).toHaveURL(/#\/initialization$/)
      if (stay) {
        await expect(page.getByRole('button', { name: 'Retry', exact: true })).toBeVisible()
        expect(await answers()).toHaveLength(1)
        return
      }
      const accepted = scenario === 'approval'
      const review = page.locator('.startup-plan')
      await expect(review).toBeVisible()
      await expect(review.locator('.timer')).toHaveCount(0)
      expect(await answers()).toEqual([])
      await app.evidence(`managed-recovery-plan-${accepted ? 'approve' : 'reject'}`)
      await review
        .getByRole('button', { name: accepted ? 'Apply and start' : 'Cancel', exact: true })
        .click()
      await expect.poll(answers).toEqual([{ id: 'resume-plan-fixture', accepted }])
      if (accepted) await expect(page).toHaveURL(/#\/home$/)
      else await expect(page.getByRole('button', { name: 'Retry', exact: true })).toBeVisible()
    })
  }
})
