// @vitest-environment vue-client
import { expect, it, vi } from 'vite-plus/test'
import { defineComponent, h } from 'vue'
import { createI18n } from 'vue-i18n'
import { fire, testView } from '../../../tests/vueRenderer'
import bootstrap from '@/host/i18n/bootstrap/zh-CN.json'
import TabAdvanced from './TabAdvanced.vue'

vi.mock('./components/UpgradeBackupSettings.vue', () => ({ default: { render: () => null } }))
vi.mock('ant-design-vue', () => ({
  message: { error: vi.fn(), success: vi.fn() },
}))

it('在设置的高级页调用宿主日志导出，不索取分身或后端路径', async () => {
  const exportLogs = vi.fn().mockResolvedValue({ success: true, zipPath: 'logs.zip' })
  const showItemInFolder = vi.fn()
  vi.stubGlobal('window', {
    electronAPI: { exportLogs, showItemInFolder, getLogger: () => ({ info() {}, error() {} }) },
  })
  const view = testView(defineComponent(() => () => h(TabAdvanced, { openDevTools: vi.fn() })))
  view.stub({ AButton: 'button' })
  const logButton = '导出 MAS 日志'
  view.app.use(
    createI18n({
      legacy: false,
      locale: 'zh-CN',
      messages: {
        'zh-CN': { bootstrap, core: { setting: { advanced: { exportLog: logButton } } } },
      },
      missingWarn: false,
      fallbackWarn: false,
    })
  )
  try {
    view.mount()
    const label = view.find('span', logButton)!
    const row = label.parent!.parent!
    const button = row.children.find(child => child.tag === 'button')!
    await fire(button, 'onClick')
    await vi.waitFor(() => expect(showItemInFolder).toHaveBeenCalledWith('logs.zip'))
    expect(exportLogs).toHaveBeenCalledExactlyOnceWith({
      title: bootstrap.logs.package,
      zipFilterName: bootstrap.misc.zipArchive,
    })
  } finally {
    view.app.unmount()
    vi.unstubAllGlobals()
  }
})
