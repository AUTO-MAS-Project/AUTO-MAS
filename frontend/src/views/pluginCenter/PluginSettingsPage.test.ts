import { expect, it, vi } from 'vite-plus/test'
import { createSSRApp, h } from 'vue'
import { renderToString } from '@vue/server-renderer'
import { createI18n } from 'vue-i18n'
import { createMemoryHistory, createRouter, RouterView } from 'vue-router'
import { QueryClient, VueQueryPlugin } from '@tanstack/vue-query'
import Antd, { message } from 'ant-design-vue'
import { BackgroundTaskState, Service } from '@/api'
import PluginSettingsPage from '@/views/pluginCenter/PluginSettingsPage.vue'

vi.mock('@/views/pluginCenter/usePluginCenterData', () => ({
  usePluginModelContext: () => ({
    value: { texts: { text: () => undefined, tags: () => undefined }, appIcon: '' },
  }),
}))
vi.mock('@/components/DocLink.vue', () => ({ default: { render: () => null } }))
vi.mock('@/shared/utils/analytics', () => ({
  beginAnalyticsOperation: () => ({ finish: vi.fn() }),
}))
vi.mock('@/i18n', () => ({
  translate: (key: string) => key,
  normalizeLocale: (language: string) => language,
  fallbackLocales: () => [],
  i18nRevision: { value: 0 },
  i18n: { global: { locale: { value: 'en-US' } } },
}))
vi.mock('@/shared/composables/useAppLifecycle', () => ({
  beginIntentionalBackendRestart: vi.fn(),
  endIntentionalBackendRestart: vi.fn(),
}))
vi.mock('@/shared/services/websocket/subscriptions', () => ({
  subscribe: vi.fn(),
  unsubscribe: vi.fn(),
}))
vi.mock('@/shared/services/websocket/connection', () => ({ reconnectNow: vi.fn() }))

it('插件设置页通过注册记录提交配置按钮并确认后台结果', async () => {
  const button = { field: 'check', editable: true, component: 'button' }
  const config = {
    uid: 'config',
    advanced: { name: 'later-step-value' },
    ui: {
      hints: { actions: [button], advanced: [{ field: 'name' }] },
      steps: [{ key: 'actions', title: 'Actions' }, { key: 'advanced' }],
      sections: { 'group:advanced': { step: 'advanced' } },
    },
  }
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const locale = 'en-US'
  client.setQueryData(['plugins', 'settings', 'record', locale], {
    value: { requestedId: 'record', requestedLocale: locale, config, registry: {} },
  })
  vi.spyOn(Service, 'getPluginRegistryApiPluginRegistryGetPost').mockResolvedValue({ code: 200 })
  vi.spyOn(Service, 'getPluginConfigApiPluginConfigGetPost').mockResolvedValue({
    code: 200,
    data: config,
  })
  const start = vi
    .spyOn(Service, 'updatePluginConfigApiPluginConfigUpdatePost')
    .mockResolvedValue({ code: 200, triggerTasks: { 'actions.check': 'task' } })
  vi.spyOn(Service, 'getBackgroundTaskApiBackgroundTasksGetPost').mockResolvedValue({
    code: 200,
    data: { state: BackgroundTaskState.SUCCEEDED },
  })
  const success = vi.spyOn(message, 'success').mockImplementation(vi.fn())
  vi.spyOn(message, 'error').mockImplementation(vi.fn())
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/:pluginId', component: PluginSettingsPage }],
  })
  try {
    await router.push('/record')
    const app = createSSRApp(() => h(RouterView))
    app.use(router).use(Antd).use(VueQueryPlugin, { queryClient: client })
    app.use(createI18n({ legacy: false, locale, missingWarn: false, fallbackWarn: false }))
    let action!: (hint: typeof button, value: string | boolean) => void
    app.mixin({
      created() {
        if (this.$options.__name === 'DeclarativeForm')
          action = (hint, value) => this.$emit('action', 'actions', hint, value)
      },
    })
    await renderToString(app)
    action(button, true)
    await vi.waitFor(() => expect(success).toHaveBeenCalledTimes(1))
    expect(start.mock.calls.map(([body]) => body)).toEqual([
      { recordId: 'record', data: { actions: { check: true } } },
    ])
  } finally {
    client.clear()
    vi.restoreAllMocks()
  }
})
