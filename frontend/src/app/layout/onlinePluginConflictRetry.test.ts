// @vitest-environment vue-client
import { beforeEach, expect, it, vi } from 'vite-plus/test'
import { ref } from 'vue'
import { createI18n } from 'vue-i18n'
import { fire, testView } from '../../../tests/vueRenderer'
import zhCN from '@/platform/i18n/bootstrap/zh-CN.json'
import type {
  ConflictPlugin,
  PluginConflictReport,
} from '../../../electron/services/runtime/pluginConflictReport'
import PluginsView from '@/modules/plugin-center/PluginsView.vue'
import UpdateDownloadModal from './UpdateDownloadModal.vue'

const submit = vi.fn()
const report: PluginConflictReport = {
  operationId: 'preview',
  outcome: 'query_incomplete',
  stage: 'candidate.solve',
  message: '发行源超时',
  retryable: true,
  conflicts: [],
}
const choices: ConflictPlugin[] = [
  {
    pluginName: 'example',
    packageName: 'auto-mas-example',
    displayName: '示例插件',
    installedVersion: '1.0',
    effectiveSpecifier: 'auto-mas-example>=1.0',
    requiresDist: [],
    dependents: [],
    affectedData: { scripts: 0, plans: 0, games: 0 },
  },
]

vi.mock('vue-router', () => ({
  useRoute: () => ({ name: 'PluginUpdates' }),
  useRouter: () => ({}),
}))
vi.mock('@/shared/ui', async () => {
  const { defineComponent, h } = await import('vue')
  return {
    AppPage: defineComponent(
      (_, { slots }) =>
        () =>
          h('main', slots.default?.())
    ),
    PageHeader: { render: () => null },
    PageSurface: { render: () => null },
  }
})
vi.mock('@/shared/ui/AppModal.vue', async () => {
  const { defineComponent, h } = await import('vue')
  return {
    default: defineComponent(
      (_, { slots }) =>
        () =>
          h('div', slots.default?.())
    ),
  }
})
vi.mock('@/modules/plugin-center/installed/InstalledPane.vue', () => ({ default: {} }))
vi.mock('@/modules/plugin-center/market/MarketPane.vue', () => ({ default: {} }))
vi.mock('@/modules/plugin-center/updates/UpdatesPane.vue', () => ({ default: {} }))
vi.mock('@/modules/plugin-center/components/PluginBatchDialog.vue', () => ({ default: {} }))
vi.mock('@/modules/plugin-center/usePluginCenter', () => ({
  providePluginCenter: () => ({
    batch: { available: ref(false) },
    data: {
      registry: { loaded: ref(true) },
      installed: ref([]),
      market: ref([]),
      updates: ref([]),
    },
    installedCategory: ref('all'),
    marketHideInstalled: ref(false),
    marketTag: ref(null),
    installation: {
      conflictFailure: ref({
        report,
        preview: { operationId: report.operationId, choices, report },
      }),
      previewBusy: ref(false),
      canRetryPreview: ref(true),
      closeConflict: vi.fn(),
      retryConflict: () => submit(),
      previewUninstalls: (uninstalls: string[]) => submit(uninstalls),
    },
  }),
}))
vi.mock('@/platform/lifecycle/useAppLifecycle', () => ({
  beginIntentionalBackendRestart: vi.fn(),
  endIntentionalBackendRestart: vi.fn(),
}))
vi.mock('@/shared/composables/useConfirm', () => ({ useConfirm: () => ({ confirm: vi.fn() }) }))
vi.mock('@/modules/update/public/useUpdateDownload', () => ({
  useUpdateDownload: () => ({
    status: ref('failed'),
    modalVisible: ref(true),
    latestVersion: ref('v5.10.0-beta.1'),
    conflictReport: ref(report),
    conflictPreview: ref({ operationId: report.operationId, choices, report }),
    previewBusy: ref(false),
    retryPreflight: submit,
    reset: vi.fn(),
  }),
}))

beforeEach(() => submit.mockClear())

it.each([
  ['插件中心', PluginsView],
  ['整包升级', UpdateDownloadModal],
])('%s 可以按原选择重试，只有插件中心可以改选卸载', async (_name, component) => {
  const view = testView(component)
  view.stub({ AAlert: 'div', AButton: 'button', ASegmented: 'div' })
  view.app.use(
    createI18n({
      legacy: false,
      locale: 'zh-CN',
      messages: { 'zh-CN': { bootstrap: zhCN } },
      missingWarn: false,
      fallbackWarn: false,
    })
  )
  view.mount()
  try {
    const checkbox = view.find('input')!
    const retry = view.find('button', '按原选择重新预检')
    if (component === UpdateDownloadModal) expect(checkbox).toBeFalsy()
    else expect(checkbox.props.checked).toBe(false)
    expect(retry?.props.disabled).toBe(false)
    await fire(retry!, 'onClick')
    expect(submit).toHaveBeenCalledExactlyOnceWith()

    if (component === UpdateDownloadModal) return
    await fire(checkbox, 'onChange', { target: { checked: true } })
    await fire(checkbox, 'onChange', { target: { checked: false } })
    await fire(view.find('button', '重新预检')!, 'onClick')
    expect(submit).toHaveBeenLastCalledWith([])
  } finally {
    view.app.unmount()
  }
})
