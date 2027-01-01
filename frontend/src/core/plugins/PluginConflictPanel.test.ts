// @vitest-environment vue-client
import { expect, it, vi } from 'vite-plus/test'
import { defineComponent, h, nextTick, ref } from 'vue'
import { createI18n } from 'vue-i18n'
import { fire, testView } from '../../../tests/vueRenderer'
import zhCN from '@/core/i18n/bootstrap/zh-CN.json'
import PluginConflictPanel from './PluginConflictPanel.vue'

const AlertStub = defineComponent({
  props: {
    type: { type: String, default: undefined },
    message: { type: String, default: undefined },
  },
  setup(props, { slots }) {
    return () =>
      h('div', { role: 'alert', 'data-type': props.type }, [props.message, slots.description?.()])
  },
})

const CollapseStub = defineComponent(
  (_, { slots }) =>
    () =>
      h('details', slots.default?.())
)
const CollapsePanelStub = defineComponent({
  props: { header: { type: String, default: undefined } },
  setup(props, { slots }) {
    return () => h('div', [h('summary', props.header), slots.default?.()])
  },
})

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
  view.stub({ AAlert: 'div', AButton: 'button', ACheckbox: 'input', ACheckboxGroup: 'div' })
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

it('批次冲突卸载跟随同一份草稿，撤掉不带回，新勾选不丢失', async () => {
  const draft = ref<string[]>(['a'])
  const preview = vi.fn()
  const choices = ['a', 'b'].map(pluginName => ({
    pluginName,
    packageName: pluginName,
    displayName: pluginName,
    installedVersion: '1',
    effectiveSpecifier: null,
    requiresDist: [],
    dependents: [],
    affectedData: { scripts: 0, plans: 0, games: 0 },
  }))
  const view = testView(
    defineComponent(
      () => () =>
        h(PluginConflictPanel, {
          report: {
            outcome: 'unsolvable',
            confirmedUninstalls: ['a'],
            stage: 'solve',
            retryable: true,
            message: '冲突',
            conflicts: [],
          },
          selectedUninstalls: draft.value,
          'onUpdate:selectedUninstalls': (names: string[]) => {
            draft.value = names
          },
          uninstallChoices: choices,
          requestPreview: preview,
        })
    )
  )
  view.stub({ AAlert: 'div', AButton: 'button', ACheckbox: 'input', ACheckboxGroup: 'div' })
  view.app.use(
    createI18n({ legacy: false, locale: 'zh-CN', messages: { 'zh-CN': { bootstrap: zhCN } } })
  )
  view.mount()
  try {
    draft.value = []
    await nextTick()
    expect(view.find('input')?.props.checked).toBe(false)
    const second = view.all().filter(el => el.tag === 'input')[1]!
    await fire(second, 'onChange', { target: { checked: true } })
    await nextTick()
    expect(draft.value).toEqual(['b'])
    await fire(view.find('button', '重新预检')!, 'onClick')
    expect(preview).toHaveBeenCalledExactlyOnceWith(['b'])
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
              pluginName: 'maaend_adapter',
              packageName: 'auto-mas-maaend-adapter',
              displayName: 'maaend_adapter',
              installedVersion: null,
              effectiveSpecifier: null,
              requiresDist: [],
              dependents: [],
              affectedData: { scripts: 3, plans: 1, games: 0 },
            },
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
            sourceCommit: 'hidden-commit',
            lockSha256: 'hidden-lock',
            resolved: [
              { packageName: 'auto-mas-test', version: '2.0' },
              { packageName: 'auto-mas-maaend-adapter', version: '1.0' },
              { packageName: 'dep', version: '1.0' },
            ],
            removed: [{ packageName: 'old', version: '1.0' }],
          },
        })
    )
  )
  view.stub({ AAlert: 'div', ATag: 'span' })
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
    expect(view.text()).toContain('示例插件')
    expect(view.text()).toContain('MaaEnd 专项')
    expect(view.text()).toContain('3 个托管配置 · 1 个计划')
    expect(view.text()).toContain('2.0')
    expect(view.text()).not.toContain('hidden-commit')
    expect(view.text()).not.toContain('hidden-lock')
  } finally {
    view.app.unmount()
  }
})

it.each([
  {
    code: 'YANK_QUERY_INCOMPLETE',
    queryIssues: [{ packageName: 'plugin-x', version: '1.0.0b4', reason: 'timeout' as const }],
    title: '未能核实插件撤包状态',
    detail: 'plugin-x 1.0.0b4 · 请求超时',
    hint: '查询失败不代表插件已撤包',
    unrelated: '数据站',
  },
  {
    code: 'RELEASE_CATALOG_UNAVAILABLE',
    queryIssues: [{ reason: 'target_mismatch' as const }],
    title: '未能核实插件清单',
    detail: '清单与目标版本不符',
    hint: '检查数据站连接',
    unrelated: 'PyPI',
  },
])(
  '预检 $code 只显示对应的查询原因与重试建议',
  ({ code, queryIssues, title, detail, hint, unrelated }) => {
    const view = testView(
      defineComponent(
        () => () =>
          h(PluginConflictPanel, {
            report: {
              code,
              queryIssues,
              outcome: 'query_incomplete',
              stage: 'candidate.input',
              retryable: true,
              message: '',
              conflicts: [],
            },
          })
      )
    )
    view.app.use(
      createI18n({ legacy: false, locale: 'zh-CN', messages: { 'zh-CN': { bootstrap: zhCN } } })
    )
    view.app.component('AAlert', AlertStub)
    view.app.component('ACollapse', CollapseStub)
    view.app.component('ACollapsePanel', CollapsePanelStub)
    view.stub({ ATag: 'span' })
    view.mount()
    try {
      expect(view.text()).toContain(title)
      expect(view.text()).toContain(detail)
      expect(view.text()).toContain(hint)
      expect(view.text()).not.toContain(unrelated)
      expect(view.find('input')).toBeFalsy()
    } finally {
      view.app.unmount()
    }
  }
)

it('全部查询失败展示访问错误，技术信息折叠，不产生卸载选项', () => {
  const view = testView(
    defineComponent(
      () => () =>
        h(PluginConflictPanel, {
          batch: true,
          report: {
            code: 'UV_METADATA_READ_FAILED',
            outcome: 'query_incomplete',
            stage: 'candidate.solve',
            retryable: true,
            message: 'original diagnostic',
            conflicts: [],
            diagnostics: {
              sources: [
                { source: 'tsinghua', httpStatus: 403, reason: 'access' },
                { source: 'pypi', reason: 'network' },
              ],
              references: [],
            },
          },
        })
    )
  )
  view.app.use(
    createI18n({ legacy: false, locale: 'zh-CN', messages: { 'zh-CN': { bootstrap: zhCN } } })
  )
  view.app.component('AAlert', AlertStub)
  view.app.component('ACollapse', CollapseStub)
  view.app.component('ACollapsePanel', CollapsePanelStub)
  view.stub({ ATag: 'span' })
  view.mount()
  try {
    expect(view.text()).toContain('下载源拒绝访问')
    expect(view.text()).toContain('HTTP 403')
    expect(view.text()).not.toContain('仅用 PyPI 重新预览')
    expect(view.text()).toContain('本次变更尚未应用')
    expect(view.find('input')).toBeFalsy()
    expect(view.all().filter(node => node.tag === 'details' && node.props.open)).toHaveLength(0)
  } finally {
    view.app.unmount()
  }
})

it('备份空间不足时直接显示容量提示，无需展开技术信息', () => {
  const message = '预计需要 8.00 GiB，当前可用 2.00 GiB，请释放空间后重试'
  const view = testView(
    defineComponent(
      () => () =>
        h(PluginConflictPanel, {
          report: {
            code: 'INSUFFICIENT_DISK_SPACE',
            outcome: 'failed',
            stage: 'backup-quiescent',
            retryable: true,
            message,
            conflicts: [],
          },
        })
    )
  )
  view.app.component('AAlert', AlertStub)
  view.app.component('ACollapse', CollapseStub)
  view.app.component('ACollapsePanel', CollapsePanelStub)
  view.stub({ AButton: 'button', ATag: 'span' })
  view.app.use(
    createI18n({ legacy: false, locale: 'zh-CN', messages: { 'zh-CN': { bootstrap: zhCN } } })
  )
  view.mount()
  try {
    const alert = view.all().find(node => node.props.role === 'alert')
    expect(alert && view.text(alert)).toContain(message)
  } finally {
    view.app.unmount()
  }
})
