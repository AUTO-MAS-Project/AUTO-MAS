// @vitest-environment vue-client
import { expect, it, vi } from 'vite-plus/test'
import { defineComponent, h, nextTick } from 'vue'
import { createI18n } from 'vue-i18n'
import { fire, testView } from '../../../tests/vueRenderer'
import zhCN from '@/i18n/bootstrap/zh-CN.json'
import PluginConflictPanel from './PluginConflictPanel.vue'

it('显示约束和受影响数据，重新预检只传用户勾选的卸载项', async () => {
  const requestPreview = vi.fn()
  const affectedData = { scripts: 2, plans: 1, games: 0 }
  const view = testView(
    defineComponent(
      () => () =>
        h(PluginConflictPanel, {
          report: {
            operationId: 'preview',
            outcome: 'unsolvable',
            stage: 'candidate.solve',
            message: '无可行解',
            retryable: false,
            conflicts: [
              {
                packageName: 'auto-mas-core',
                requirements: ['auto-mas-core==2.0'],
                affectedData,
                dependents: ['示例托管插件'],
              },
            ],
          },
          uninstallChoices: [
            {
              pluginName: 'example',
              packageName: 'auto-mas-example',
              displayName: '示例托管插件',
              installedVersion: '1.0',
              effectiveSpecifier: 'auto-mas-example>=1.0',
              requiresDist: ['auto-mas-core==2.0'],
              dependents: [],
              affectedData,
            },
          ],
          requestPreview,
          allowClearedSelection: true,
        })
    )
  )
  view.stub({ AAlert: 'div', AButton: 'button' })
  view.app.use(
    createI18n({ legacy: false, locale: 'zh-CN', messages: { 'zh-CN': { bootstrap: zhCN } } })
  )
  view.mount()
  try {
    expect(view.find('code', 'auto-mas-core==2.0')).toBeTruthy()
    expect(view.find('dd', '示例托管插件')).toBeTruthy()
    expect(view.find('dd', '2 个托管配置、1 个计划、0 个游戏配置')).toBeTruthy()
    expect(view.find('button', '重新预检')?.props.disabled).toBe(true)
    const checkbox = view.find('input')!
    await fire(checkbox, 'onChange', { target: { checked: true } })
    await nextTick()
    const preview = view.find('button', '重新预检')!
    expect(preview.props.disabled).toBe(false)
    await fire(preview, 'onClick')
    expect(requestPreview).toHaveBeenCalledExactlyOnceWith(['example'])
    await fire(checkbox, 'onChange', { target: { checked: false } })
    expect(preview.props.disabled).toBe(false)
    await fire(preview, 'onClick')
    expect(requestPreview).toHaveBeenLastCalledWith([])
  } finally {
    view.app.unmount()
  }
})

it('确认页直接展示插件，依赖安装与移除归入默认折叠的列表', () => {
  const view = testView(
    defineComponent(
      () => () =>
        h(PluginConflictPanel, {
          uninstallChoices: [
            {
              pluginName: 'test',
              packageName: 'auto_mas_test',
              displayName: '示例插件',
              installedVersion: null,
              effectiveSpecifier: null,
              requiresDist: [],
              dependents: [],
              affectedData: { scripts: 0, plans: 0, games: 0 },
            },
          ],
          changes: {
            uninstalls: [],
            resolved: [
              { packageName: 'auto-mas-test', version: '2.0' },
              { packageName: 'dep', version: '1.0' },
            ],
            removed: [{ packageName: 'old', version: '1.0' }],
          },
        })
    )
  )
  view.stub({ AAlert: 'div' })
  view.app.use(
    createI18n({ legacy: false, locale: 'zh-CN', messages: { 'zh-CN': { bootstrap: zhCN } } })
  )
  view.mount()
  try {
    const details = view.find('details')!
    expect(details.props.open).toBeUndefined()
    expect(view.text(details)).toContain('依赖变更（2）')
    expect(view.text(details)).toContain('dep==1.0')
    expect(view.text(details)).toContain('old==1.0')
    expect(view.text(details)).not.toContain('auto-mas-test')
    expect(view.text()).toContain('auto-mas-test==2.0')
  } finally {
    view.app.unmount()
  }
})
