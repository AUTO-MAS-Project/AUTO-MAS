import type { ElectronAPI, InstallStageResult } from '../src/types/electron'
import { expect, test } from './fixtures'

type InitializationProgress = Parameters<ElectronAPI['onInitializationProgress']>[0]
type UpdateListener = Parameters<ElectronAPI['onAppUpdate']>[0]

declare global {
  interface Window {
    initializationStartupProbe: {
      progress: InitializationProgress
      finish: (result: InstallStageResult) => void
      failUpgrade: () => void
      repairRestarts: () => number
    }
  }
}

test.describe('@init main-process startup status', () => {
  for (const outcome of ['success', 'failure', 'upgrade-repair'] as const) {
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
        let repair: InstallStageResult | undefined
        let repairStarts = 0
        const updateListeners = new Set<UpdateListener>()
        let finish!: (result: InstallStageResult) => void
        let startup = new Promise<InstallStageResult>(resolve => {
          finish = result => {
            ready = result.success
            resolve(result)
          }
        })
        window.initializationStartupProbe = {
          progress: value => progressListener?.(value),
          finish: result => finish(result),
          repairRestarts: () => repairStarts,
          failUpgrade: () => {
            ready = false
            repair = {
              success: false,
              failedStage: 'backend',
              error: '无法确认后端正常退出',
              code: 'STARTUP_BLOCKED',
              retryable: false,
            }
            startup = Promise.resolve(repair)
            for (const listener of updateListeners)
              listener({
                type: 'backend-repair',
                snapshot: {
                  status: 'failed',
                  version: null,
                  source: null,
                  downloaded_size: 0,
                  file_size: 0,
                  speed: 0,
                  file: null,
                  message: repair.error!,
                },
              })
          },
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
                state: repair ? 'failed' : 'running',
                progress: repair
                  ? []
                  : [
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
              onAppUpdate: callback => {
                updateListeners.add(callback)
                return () => void updateListeners.delete(callback)
              },
              backendStart: () => {
                if (repair) repairStarts++
                return startup
              },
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
          outcome !== 'failure'
            ? { success: true }
            : {
                success: false,
                failedStage: 'backend',
                error: 'Backend startup failed for test',
                retryable: true,
              }
        )
      }, outcome)
      if (outcome !== 'failure') {
        await expect(page).toHaveURL(/#\/home$/)
        if (outcome === 'upgrade-repair') {
          await page.evaluate(() => window.initializationStartupProbe.failUpgrade())
          await expect(page).toHaveURL(/#\/initialization$/)
          await expect(page.getByText('无法确认后端正常退出', { exact: true })).toBeVisible()
          await expect(page.getByRole('button', { name: /^重\s*试$/ })).toHaveCount(0)
          expect(
            await page.evaluate(() => window.initializationStartupProbe.repairRestarts())
          ).toBe(0)
        }
      } else {
        await expect(
          page.getByText('Backend startup failed for test', { exact: true })
        ).toBeVisible()
        await expect(page.getByRole('button', { name: /^重\s*试$/ })).toBeVisible()
      }
    })
  }
})
