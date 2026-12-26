// @vitest-environment vue-client
import { afterEach, beforeEach, expect, it, vi } from 'vite-plus/test'
import { defineComponent, h, ref } from 'vue'
import { fire, testView } from '../../../../tests/vueRenderer'
import { configEditorTaskIds } from '@/composables/configEditorTaskOwnership'
import GeneralUserEdit from './GeneralUserEdit.vue'

const mocks = vi.hoisted(() => ({
  start: vi.fn(),
  stop: vi.fn(),
  subscribe: vi.fn(),
  unsubscribe: vi.fn(),
  ensureBackup: vi.fn(async () => {}),
  message: { error: vi.fn(), success: vi.fn(), warning: vi.fn() },
}))
vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }))
vi.mock('vue-router', () => ({
  useRoute: () => ({ params: { scriptId: 'script', userId: 'user' } }),
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
}))
vi.mock('ant-design-vue', () => ({ message: mocks.message }))
vi.mock('@ant-design/icons-vue', () => ({
  EyeOutlined: { render: () => null },
  HistoryOutlined: { render: () => null },
  SettingOutlined: { render: () => null },
}))
vi.mock('@/components/ui', () => ({
  ConfigEditShell: defineComponent({
    setup:
      (_, { slots }) =>
      () =>
        h('section', slots.header?.()),
  }),
  SectionCard: { render: () => null },
}))
// Render the actual GeneralUserEdit header slot and emit the same event as its real config button.
vi.mock('@/components/UserEditHeader.vue', () => ({
  default: defineComponent({
    emits: ['config'],
    setup:
      (_, { emit }) =>
      () =>
        h('button', { onClick: () => emit('config') }, 'open-config'),
  }),
}))
vi.mock('@/components/blocks/internal/UserAccountHeading.vue', () => ({
  default: { render: () => null },
}))
vi.mock('@/components/blocks/internal/UserBasicInfoFields.vue', () => ({
  default: { render: () => null },
}))
vi.mock('@/components/ConfigLockPanel.vue', () => ({ default: { render: () => null } }))
vi.mock('@/components/ExtraScriptSection.vue', () => ({ default: { render: () => null } }))
vi.mock('@/components/UserNotifyConfig.vue', () => ({ default: { render: () => null } }))
vi.mock('./GeneralUserConfigurationSection.vue', () => ({ default: { render: () => null } }))
vi.mock('@/views/EditView/User/components/ConfigRestoreSection.vue', () => ({
  default: { render: () => null },
}))
vi.mock('@/composables/useScriptConfigLock', () => ({
  useScriptConfigLock: () => ({ configLocked: ref(false) }),
}))
vi.mock('@/composables/useUserApi.ts', () => ({
  useUserApi: () => ({
    addUser: vi.fn(),
    updateUser: vi.fn(),
    getUsers: async () => ({
      code: 200,
      index: [{ uid: 'user', type: 'GeneralUserConfig' }],
      data: { user: { Info: { Name: 'fixture' } } },
    }),
    loading: ref(false),
    error: ref(null),
  }),
}))
vi.mock('@/composables/useScriptApi.ts', () => ({
  useScriptApi: () => ({ getScript: async () => ({ name: 'fixture' }), error: ref(null) }),
}))
vi.mock('@/composables/useSaveQueue', () => ({ useSaveQueue: () => ({ enqueue: vi.fn() }) }))
vi.mock('@/composables/useConfirm', () => ({ useConfirm: () => ({ confirm: vi.fn() }) }))
vi.mock('@/composables/useConfigBackupApi', () => ({
  useConfigBackupApi: () => ({ restoreApi: {}, ensureBackup: mocks.ensureBackup }),
}))
vi.mock('@/composables/useWebSocket.ts', () => ({
  useWebSocket: () => ({ subscribe: mocks.subscribe, unsubscribe: mocks.unsubscribe }),
}))
vi.mock('@/composables/useTaskApi', () => ({
  requestScriptConfigStart: mocks.start,
  stopNativeConfig: mocks.stop,
}))

beforeEach(() => {
  vi.useFakeTimers()
  vi.clearAllMocks()
  vi.stubGlobal('window', {
    setTimeout,
    clearTimeout,
    electronAPI: {
      getLogger: () => ({ info: vi.fn(), debug: vi.fn(), warn: vi.fn(), error: vi.fn() }),
    },
  })
  mocks.subscribe.mockImplementation(({ type }: { type: string }) => type)
})
afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

it.each([false, true])('实际通用账号编辑卸载（停止失败=%s）释放配置页归属', async fail => {
  let resolveStart!: (value: unknown) => void
  mocks.start.mockImplementationOnce(
    () =>
      new Promise(resolve => {
        resolveStart = resolve
      })
  )
  if (fail) mocks.stop.mockRejectedValueOnce(new Error('fixture stop failure'))
  else mocks.stop.mockResolvedValueOnce({ code: 200 })
  const view = testView(GeneralUserEdit)
  view.mount()
  await vi.advanceTimersByTimeAsync(0)
  await fire(view.find('button', 'open-config')!, 'onClick')
  expect(mocks.start).toHaveBeenCalledWith('user', false, 'user')
  expect(configEditorTaskIds.has('general-config')).toBe(false)
  resolveStart({ code: 200, taskId: 'general-config' })
  await vi.advanceTimersByTimeAsync(0)
  expect(configEditorTaskIds.has('general-config')).toBe(true)
  view.app.unmount()
  await vi.advanceTimersByTimeAsync(0)
  expect(mocks.stop).toHaveBeenCalledWith('general-config')
  expect(configEditorTaskIds.has('general-config')).toBe(false)
})

it.each([false, true])(
  'unmount before the General config start response leaves late sessions unclaimed (stop fails: %s)',
  async fail => {
    const taskId = `general-late-${fail}`
    let resolveStart!: (value: unknown) => void
    mocks.start.mockImplementationOnce(
      () =>
        new Promise(resolve => {
          resolveStart = resolve
        })
    )
    mocks.stop.mockReset()
    if (fail) mocks.stop.mockRejectedValueOnce(new Error('fixture stop failure'))
    else mocks.stop.mockResolvedValueOnce({ code: 200 })
    const view = testView(GeneralUserEdit)
    view.mount()
    await vi.advanceTimersByTimeAsync(0)
    await fire(view.find('button', 'open-config')!, 'onClick')
    expect(mocks.start).toHaveBeenCalledWith('user', false, 'user')
    view.app.unmount()
    await vi.advanceTimersByTimeAsync(0)
    expect(mocks.stop).not.toHaveBeenCalled()
    const timersBeforeResponse = vi.getTimerCount()
    resolveStart({ code: 200, taskId })
    await vi.advanceTimersByTimeAsync(0)
    expect({
      stop: mocks.stop.mock.calls,
      claimed: configEditorTaskIds.has(taskId),
      subscriptions: mocks.subscribe.mock.calls.length,
      extraTimers: vi.getTimerCount() - timersBeforeResponse,
      startedNotice: mocks.message.success.mock.calls.length,
    }).toEqual({
      stop: [[taskId]],
      claimed: false,
      subscriptions: 0,
      extraTimers: 0,
      startedNotice: 0,
    })
  }
)
