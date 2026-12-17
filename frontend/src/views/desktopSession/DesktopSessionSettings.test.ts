// @vitest-environment vue-client
import { expect, it, vi } from 'vite-plus/test'
import { defineComponent, h, reactive, ref } from 'vue'
import { message } from 'ant-design-vue'
import { saveConfig } from '@/utils/config'
import { testView, fire } from '../../../tests/vueRenderer'
import DesktopSessionSettings from './DesktopSessionSettings.vue'
import messages from '../../../electron/services/desktopSessionMessages.json'

const confirmMock = vi.hoisted(() => vi.fn(async () => true))

vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }))
vi.mock('ant-design-vue', () => ({ message: { error: vi.fn(), info: vi.fn(), success: vi.fn() } }))
vi.mock('@ant-design/icons-vue', () => ({ BlockOutlined: { render: () => null } }))
vi.mock('@/composables/useConfirm', () => ({ openConfirm: confirmMock }))
vi.mock('@/utils/config', () => ({ getConfig: async () => ({}), saveConfig: vi.fn() }))
vi.mock('@/components/ui/SectionCard.vue', () => ({
  default: defineComponent(
    (_, { slots }) =>
      () =>
        h('section', [...(slots.default?.() ?? []), ...(slots.footer?.() ?? [])])
  ),
}))
vi.mock('@/components/ui/SettingRow.vue', () => ({
  default: defineComponent(
    (_, { slots }) =>
      () =>
        h('row', slots.default?.())
  ),
}))
vi.mock('./useDesktopSessionTargets', () => ({
  useDesktopSessionTargets: () => ({
    candidates: ref([]),
    rows: ref([]),
    launchIds: ref([]),
    load: vi.fn(),
  }),
}))

it('任务分身默认注销，改为保持或断开前先弹窗确认资源与 UU 远程风险', async () => {
  confirmMock.mockReset()
  const DesktopSession = reactive<{ IdleClosePolicy?: 'logoff' | 'disconnect' | 'keep' }>({})
  const save = vi.fn(async (_group: string, patch: object) => {
    Object.assign(DesktopSession, patch)
    return true
  })
  const view = testView(
    defineComponent(
      () => () =>
        h(DesktopSessionSettings, {
          active: true,
          settings: { DesktopSession },
          handleSettingGroupChange: save,
        })
    )
  )
  view.stub({
    'a-alert': 'alert',
    'a-select': 'select',
    'a-button': 'button',
    'a-switch': 'switch',
    'a-list': 'list',
    'a-list-item': 'item',
    'a-tag': 'tag',
  })
  view.mount()
  try {
    const select = view
      .all()
      .find(el => el.props['aria-label'] === 'bootstrap.desktopSession.idlePolicy')!
    const warning = () =>
      view.all().some(el => el.props.message === 'bootstrap.desktopSession.idleWarning')
    expect(select.props.value).toBe('logoff')
    expect(warning()).toBe(false)

    // 取消确认时保持默认自动注销且不落盘。
    confirmMock.mockResolvedValueOnce(false)
    await fire(select, 'onChange', 'disconnect')
    expect(confirmMock).toHaveBeenCalledWith(
      expect.objectContaining({
        tone: 'warning',
        description: 'bootstrap.desktopSession.idleWarning',
      })
    )
    expect(save).not.toHaveBeenCalled()
    expect(warning()).toBe(false)

    // 确认后落盘并展示风险提示。
    confirmMock.mockResolvedValueOnce(true)
    await fire(select, 'onChange', 'disconnect')
    expect(save).toHaveBeenLastCalledWith('DesktopSession', { IdleClosePolicy: 'disconnect' })
    expect(warning()).toBe(true)

    // 已处于非自动注销状态时切换不再重复弹窗。
    await fire(select, 'onChange', 'keep')
    expect(confirmMock).toHaveBeenCalledTimes(2)
    expect(save).toHaveBeenLastCalledWith('DesktopSession', { IdleClosePolicy: 'keep' })
    expect(warning()).toBe(true)

    // 切回默认自动注销无需弹窗。
    await fire(select, 'onChange', 'logoff')
    expect(confirmMock).toHaveBeenCalledTimes(2)
    expect(save).toHaveBeenLastCalledWith('DesktopSession', { IdleClosePolicy: 'logoff' })
    expect(warning()).toBe(false)

    expect(messages['zh-CN'].idleWarning).toMatch(/资源.*UU 远程/)
  } finally {
    view.app.unmount()
  }
})

it('保存最小化到托盘偏好，并反馈已保存登录方式的清除结果', async () => {
  const desktopSessionClearCredentials = vi
    .fn()
    .mockResolvedValueOnce({ cleared: true })
    .mockResolvedValueOnce({ cleared: false })
  vi.stubGlobal('window', {
    electronAPI: {
      desktopSessionSupported: async () => true,
      desktopSessionClearCredentials,
    },
  })
  const view = testView(
    defineComponent(
      () => () =>
        h(DesktopSessionSettings, {
          active: true,
          settings: {},
          handleSettingGroupChange: async () => true,
        })
    )
  )
  view.stub({
    'a-switch': 'switch',
    'a-alert': 'alert',
    'a-select': 'select',
    'a-button': 'button',
    'a-list': 'list',
    'a-list-item': 'item',
    'a-tag': 'tag',
  })
  view.mount()
  try {
    const button = () => view.find('button', 'bootstrap.desktopSession.clearCredentials')!
    await vi.waitFor(() => expect(button().props.disabled).toBe(false))
    const toggle = view.find('switch')!
    expect(toggle.props.checked).toBe(false)
    await fire(toggle, 'onChange', true)
    await vi.waitFor(() => expect(toggle.props.checked).toBe(true))
    expect(saveConfig).toHaveBeenCalledWith({ desktopSessionMinimizeToTray: true })

    await fire(button(), 'onClick')
    await vi.waitFor(() =>
      expect(message.success).toHaveBeenCalledWith('bootstrap.desktopSession.credentialsCleared')
    )
    await fire(button(), 'onClick')
    await vi.waitFor(() =>
      expect(message.info).toHaveBeenCalledWith('bootstrap.desktopSession.credentialsEmpty')
    )
  } finally {
    view.app.unmount()
    vi.unstubAllGlobals()
  }
})
