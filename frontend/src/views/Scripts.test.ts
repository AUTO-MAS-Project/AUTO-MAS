// @vitest-environment vue-client
import { afterEach, expect, it, vi } from 'vite-plus/test'
import { nextTick } from 'vue'
import { createI18n } from 'vue-i18n'
import { testView, fire } from '../../tests/vueRenderer'

vi.mock('@/views/scripts/components/ScriptTable.vue', async () => {
  const { h } = await import('vue')
  return {
    default: {
      inheritAttrs: false,
      emits: ['startMaaConfig', 'startWhimboxConfig'],
      setup:
        (_: unknown, { emit }: { emit: (event: string, script: { id: string }) => void }) =>
        () =>
          ['startMaaConfig', 'startWhimboxConfig'].map(event =>
            h('button', { onClick: () => emit(event, { id: 'script' }) }, event)
          ),
    },
  }
})
vi.mock('@/views/scripts/components/ScriptCreateDialog.vue', () => ({
  default: { render: () => null },
}))
vi.mock('@/components/DocLink.vue', () => ({ default: { render: () => null } }))
vi.mock('@/router/scriptEditorRoutes', () => ({ useScriptEditorNavigation: vi.fn() }))
vi.mock('vue-router', () => ({ onBeforeRouteLeave: vi.fn() }))
vi.mock('ant-design-vue', () => ({ message: { success: vi.fn(), error: vi.fn() } }))
vi.mock('@/composables/useTaskApi', () => ({
  requestScriptConfigStart: vi.fn().mockResolvedValue({ code: 200, taskId: 'task' }),
  stopNativeConfig: vi.fn(),
}))
vi.mock('@/views/scripts/useScriptList', async () => {
  const { ref } = await import('vue')
  return {
    useScriptList: () => ({ scripts: ref([]), loadedOnce: ref(false), loadScripts: vi.fn() }),
  }
})
vi.mock('@/composables/useScriptApi', () => ({ useScriptApi: () => ({}) }))
vi.mock('@/composables/useUserApi', () => ({ useUserApi: () => ({}) }))
vi.mock('@/composables/useTemplateApi', () => ({
  TEMPLATE_PAGE_SIZE: 10,
  useTemplateApi: () => ({}),
}))
vi.mock('@/composables/useMaaFWEmbeddedApi', () => ({ useMaaFWEmbeddedApi: () => ({}) }))
vi.mock('@/composables/useWebSocket', () => ({
  useWebSocket: () => ({ subscribe: vi.fn(), unsubscribe: vi.fn() }),
}))
vi.mock('@/composables/useTaskRuntimeState', () => ({ onTaskRuntimeEvent: vi.fn() }))
vi.mock('@/views/scripts/useScriptCreation', () => ({ useScriptCreation: () => ({}) }))
vi.mock('@/composables/useNativeGuiSession', async () => {
  const { ref } = await import('vue')
  return { usePluginNativeGuiSession: () => ({ taskId: ref(null), dispose: vi.fn() }) }
})

afterEach(() => vi.unstubAllGlobals())

it.each([
  { event: 'startMaaConfig', mask: {}, title: 'Configuring', description: '', tip: 'Unlock tip' },
  {
    event: 'startMaaConfig',
    mask: { maaTitle: 'Configuring MAA', maaDesc: 'MAA instructions' },
    title: 'Configuring MAA',
    description: 'MAA instructions',
    tip: 'Unlock tip',
  },
  {
    event: 'startWhimboxConfig',
    mask: {},
    title: 'Configuring',
    description: '',
    tip: 'Unlock tip',
  },
  {
    event: 'startWhimboxConfig',
    mask: { whimboxUnlockTip: 'Whimbox unlock tip' },
    title: 'Configuring',
    description: '',
    tip: 'Whimbox unlock tip',
  },
])(
  'renders the configuration mask without exposing missing keys: $event / $title / $tip',
  async ({ event, mask, title, description, tip }) => {
    vi.stubGlobal('window', { electronAPI: { getLogger: () => ({ error: vi.fn() }) } })
    const { default: Scripts } = await import('./Scripts.vue')
    const view = testView(Scripts)
    view.app.use(
      createI18n({
        legacy: false,
        locale: 'ja-JP',
        fallbackLocale: ['en-US'],
        missingWarn: false,
        fallbackWarn: false,
        messages: {
          'ja-JP': {},
          'en-US': {
            core: {
              comp: { configuring: 'Configuring' },
              scripts: {
                mask: { unlockTip: 'Unlock tip', saveConfig: 'Save', saveSettings: 'Save' },
              },
            },
            plugins: {
              maa_adapter: { scripts: { mask } },
              whimbox_adapter: { scripts: { mask } },
            },
          },
        },
      })
    )
    view.stub({
      AAlert: 'div',
      AButton: 'button',
      AInput: 'input',
      ASpace: 'div',
      ASpin: 'div',
      NoData: 'div',
    })
    view.mount()
    try {
      await fire(view.find('button', event)!, 'onClick')
      await nextTick()
      expect(view.find('h2', title)).toBeDefined()
      const paragraph = view.all().find(node => node.props.class === 'mask-description')!
      expect(view.text(paragraph).replace(/\s+/g, '')).toBe(
        `${description}${tip}`.replace(/\s+/g, '')
      )
      expect(view.all(paragraph).some(node => node.tag === 'br')).toBe(Boolean(description))
      expect(view.find('button', 'Save')).toBeDefined()
    } finally {
      view.app.unmount()
    }
  }
)
