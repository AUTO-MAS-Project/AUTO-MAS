import { afterEach, expect, it, vi } from 'vite-plus/test'
import { createI18n } from 'vue-i18n'

const { modalError, subscribe } = vi.hoisted(() => ({ modalError: vi.fn(), subscribe: vi.fn() }))
vi.mock('ant-design-vue', () => ({ Modal: { error: modalError } }))
vi.mock('../../host/services/useAudioPlayer', () => ({
  useAudioPlayer: () => ({ playSound: vi.fn() }),
}))
vi.mock('../../host/services/useMaaEndIssueReport', () => ({ useMaaEndIssueReport: () => ({}) }))
vi.mock('../../host/tasks/useTaskRuntimeState', () => ({ onTaskRuntimeEvent: subscribe }))
vi.mock('@/host/i18n/backendI18n', () => ({ useBackendI18nStore: () => ({ ready: true }) }))

const composer = createI18n({
  legacy: false,
  locale: 'ja-JP',
  fallbackLocale: ['en-US', 'zh-CN'],
  missingWarn: false,
  fallbackWarn: false,
  messages: { 'ja-JP': {}, 'en-US': {}, 'zh-CN': {} },
}).global
vi.mock('@/host/i18n', async importOriginal => {
  const actual = await importOriginal<typeof import('@/host/i18n')>()
  return { ...actual, i18n: { global: composer }, te: composer.te, translate: composer.t }
})

afterEach(() => {
  modalError.mockClear()
  subscribe.mockClear()
  vi.unstubAllGlobals()
})

it.each([
  { messages: {}, paragraphs: ['Original failure'] },
  {
    messages: {
      plugins: {
        maaend_adapter: { scheduler: { modal: { maaEndFailHint: 'Export instructions' } } },
      },
    },
    paragraphs: ['Original failure', 'Export instructions'],
  },
])(
  'keeps the failure message and only renders a translated hint: $paragraphs',
  async ({ messages, paragraphs }) => {
    vi.stubGlobal('window', { electronAPI: { getLogger: () => ({}) } })
    composer.setLocaleMessage('en-US', {
      ...messages,
      core: {
        plugins: { notice: { failed: 'Task failed' } },
        comp: { exportSpecialtyIssueReport: 'Export {label} issue bundle' },
        common: { cancel: 'Cancel' },
      },
    })
    const { bootstrapTaskFeedback, disposeTaskFeedback } = await import('./useTaskFeedback')
    bootstrapTaskFeedback()
    try {
      await subscribe.mock.lastCall?.[0]({
        type: 'notice',
        notice: { sourceScriptType: 'MaaEnd', level: 'error', message: 'Original failure' },
      })
      expect(modalError).toHaveBeenCalledTimes(1)
      const modal = modalError.mock.lastCall![0]
      expect(modal).toMatchObject({
        title: 'Task failed',
        okText: 'Export MaaEnd issue bundle',
        cancelText: 'Cancel',
      })
      expect(modal.content.children.map((node: { children: string }) => node.children)).toEqual(
        paragraphs
      )
    } finally {
      modalError.mock.lastCall?.[0].afterClose()
      disposeTaskFeedback()
    }
  }
)
