// @vitest-environment vue-client
import { expect, it, vi } from 'vite-plus/test'
import { defineComponent } from 'vue'
import { createI18n } from 'vue-i18n'
import { QueryClient, VueQueryPlugin } from '@tanstack/vue-query'
import { BackgroundTaskState, PluginState, Service, TriggerUiState } from '@/api'
import * as requests from '@/shared/utils/pluginUiRequests'
import { testView } from '../../../tests/vueRenderer'
import { useGameActions } from './useGameActions'

vi.mock('@/shared/services/configUiSync', () => ({ useConfigQuery: () => ({}) }))
vi.mock('@/shared/composables/usePluginScriptTypes', () => ({
  usePluginRegistry: () => ({
    data: {
      value: {
        data: {
          demo: {
            info: { plugin_name: 'demo', state: PluginState.ENABLED },
            frontend: {
              bindings: [{ surface: 'game', page: 'main' }],
              pages: { main: { web: { entry: 'game.js', panelApi: 2 } } },
              activationId: 'active',
            },
          },
        },
      },
    },
  }),
}))

it('游戏面板区分后台动作取消与成功', async () => {
  const hint = { field: 'check', component: 'button', editable: true, state: TriggerUiState.IDLE }
  vi.spyOn(requests, 'pluginUiPost').mockResolvedValue({
    code: 200,
    triggerTasks: { 'action.check': 'task' },
  })
  vi.spyOn(Service, 'getBackgroundTaskApiBackgroundTasksGetPost')
    .mockResolvedValueOnce({ code: 200, data: { state: BackgroundTaskState.CANCELLED } })
    .mockResolvedValueOnce({ code: 200, data: { state: BackgroundTaskState.SUCCEEDED } })
  let actions!: ReturnType<typeof useGameActions>
  const view = testView(
    defineComponent(() => {
      actions = useGameActions(() => ({
        uid: 'game',
        type: {
          type: 'demo',
          configType: 'Demo',
          pluginName: 'demo',
          name: 'Demo',
          kind: 'emulator',
          defaults: {},
          hints: [],
        },
        document: { action: {}, ui: { hints: { action: [hint] } } },
      }))
      return () => null
    })
  )
  view.app.use(VueQueryPlugin, { queryClient: new QueryClient() })
  view.app.use(createI18n({ legacy: false, locale: 'en', missingWarn: false }))
  try {
    view.mount()
    const run = () => actions.editor.value.runAction('action', hint, () => true)
    expect(await run()).toBe('cancelled')
    expect(await run()).toBe('success')
  } finally {
    view.app.unmount()
    vi.restoreAllMocks()
  }
})
