// @vitest-environment vue-client
import { existsSync, mkdtempSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { expect, it, vi } from 'vite-plus/test'
import { h } from 'vue'
import { fire, testView } from '../../../tests/vueRenderer'
import { patchConfigFile, pauseWindowStateSaves } from '../../../electron/utils/configFile'

vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }))
vi.mock('ant-design-vue', () => ({ message: { error: vi.fn() } }))
vi.mock('@ant-design/icons-vue', () => ({
  BorderOutlined: () => null,
  CloseOutlined: () => null,
  MinusOutlined: () => null,
  SwitcherOutlined: () => null,
}))
vi.mock('@/core/appearance/useTheme', () => ({ useTheme: () => ({ isDark: false }) }))
vi.mock('@/core/tasks/useQueueCloseConfirmation', () => ({
  confirmCloseIfRunningTasks: async () => true,
}))
vi.mock('@/core/telemetry/analytics', () => ({ beginAnalyticsOperation: () => null }))
vi.mock('./AppClosePrompt.vue', () => ({
  default: {
    props: ['open', 'defaultAction'],
    setup:
      (
        props: { open: boolean; defaultAction: string },
        { emit }: { emit: (event: string, ...args: unknown[]) => void }
      ) =>
      () =>
        props.open
          ? h(
              'prompt',
              {
                onTray: () => emit('choose', 'tray', true),
                onQuit: () => emit('choose', 'quit', false),
              },
              props.defaultAction
            )
          : null,
  },
}))

it('备份期间关闭到托盘后，恢复窗口可立即再次通过系统关闭并退出', async () => {
  const root = mkdtempSync(join(tmpdir(), 'mas-window-controls-'))
  const file = join(root, 'frontend_config.json')
  const resume = pauseWindowStateSaves(file)
  let nativeClose!: () => void
  const windowClose = vi.fn()
  const windowHideToTray = vi.fn(async () => true)
  const saveConfig = vi.fn(async (patch: Record<string, unknown>) => patchConfigFile(file, patch))
  vi.stubGlobal('localStorage', { getItem: () => null })
  vi.stubGlobal('window', {
    electronAPI: {
      getLogger: () => ({ info: vi.fn(), error: vi.fn(), warn: vi.fn() }),
      loadConfig: async () => ({ confirmBeforeClose: true, lastCloseAction: 'quit' }),
      saveConfig,
      windowIsMaximized: async () => false,
      onWindowMaximizedChange: vi.fn(),
      onNativeWindowCloseRequested: (handler: () => void) => {
        nativeClose = handler
      },
      windowHideToTray,
      windowClose,
    },
  })
  const { default: WindowControls } = await import('./WindowControls.vue')
  const view = testView(() => h(WindowControls, { showControls: true }))
  try {
    view.mount()
    const close = () => view.all().find(el => el.props.title === 'bootstrap.comp.close')!
    await fire(close(), 'onClick')
    await vi.waitFor(() => expect(view.find('prompt', 'quit')).toBeDefined())
    await fire(view.find('prompt')!, 'onTray')
    await vi.waitFor(() => {
      expect(windowHideToTray).toHaveBeenCalledOnce()
      expect(saveConfig).toHaveBeenCalledOnce()
      expect(close().props.disabled).toBe(false)
    })
    nativeClose()
    await vi.waitFor(() => expect(view.find('prompt', 'quit')).toBeDefined())
    await fire(view.find('prompt')!, 'onQuit')
    await vi.waitFor(() => expect(windowClose).toHaveBeenCalledOnce())
    expect(existsSync(file)).toBe(false)
  } finally {
    resume()
    view.app.unmount()
    vi.unstubAllGlobals()
    rmSync(root, { recursive: true, force: true })
  }
})
