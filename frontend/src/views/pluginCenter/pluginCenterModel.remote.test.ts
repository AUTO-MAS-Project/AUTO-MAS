import { describe, expect, it, vi } from 'vite-plus/test'
import { actionEditable, actionVisible } from './pluginCenterModel'
import { batchUpdateState, showsUpdateButton } from './updates/updatesModel'
import type { MarketEntryView, PluginUpdateView } from './pluginCenterModel'

vi.mock('@/shared/utils/environment', async importOriginal => ({
  ...(await importOriginal<typeof import('@/shared/utils/environment')>()),
  isRemoteWeb: true,
}))

/** 后端界面提示里各操作都可见、可点；网页端仍要藏起改插件环境的那几个。 */
const allowed = {
  ui: {
    hints: {
      info: ['install', 'uninstall', 'enable', 'disable', 'reload'].map(field => ({
        field,
        editable: true,
      })),
    },
  },
}

describe('网页端插件环境只读', () => {
  it('安装（含升级）与卸载不显示，启停与重载照常', () => {
    expect(actionVisible(allowed, 'install')).toBe(false)
    expect(actionEditable(allowed, 'install')).toBe(false)
    expect(actionVisible(allowed, 'uninstall')).toBe(false)
    for (const action of ['enable', 'disable', 'reload'] as const) {
      expect(actionVisible(allowed, action)).toBe(true)
      expect(actionEditable(allowed, action)).toBe(true)
    }
  })

  it('更新页仍列出可更新项，但不给「更新至」与「全部更新」', () => {
    const entry = allowed as unknown as MarketEntryView
    expect(showsUpdateButton(entry, null)).toBe(false)
    const updates = [{ entry }, { entry }] as unknown as PluginUpdateView[]
    expect(batchUpdateState(updates)).toMatchObject({ visible: false, targets: [] })
  })
})
