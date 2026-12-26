// @vitest-environment vue-client
import { expect, it, vi } from 'vite-plus/test'
import { defineComponent, h, ref } from 'vue'
import { message } from 'ant-design-vue'
import { saveConfig } from '@/utils/config'
import { testView, fire } from '../../../tests/vueRenderer'
import DesktopSessionSettings from './DesktopSessionSettings.vue'

vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }))
vi.mock('ant-design-vue', () => ({ message: { error: vi.fn(), info: vi.fn(), success: vi.fn() } }))
vi.mock('@/utils/config', () => ({ getConfig: async () => ({}), saveConfig: vi.fn() }))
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

it('保留分辨率和队列设置，自启抑制默认关闭且可单独开启', async () => {
  const save = vi.fn(async () => true)
  const view = testView(
    defineComponent(
      () => () =>
        h(DesktopSessionSettings, {
          active: true,
          settings: {},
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
    expect(view.find('alert')).toBeUndefined()
    const labels = view.all().map(el => el.props['aria-label'])
    expect(labels).toContain('bootstrap.desktopSession.resolution')
    expect(labels).toContain('bootstrap.desktopSession.selectTasks')
    expect(labels).not.toContain('bootstrap.desktopSession.idlePolicy')
    const footer = view.find('footer')
    expect(footer).toBeDefined()
    expect(
      view
        .all(footer)
        .filter(el => el.tag === 'button')
        .map(el => view.text(el))
    ).toEqual([
      'bootstrap.desktopSession.clearCredentials',
      'bootstrap.desktopSession.closeLogoff',
      'bootstrap.desktopSession.open',
      'bootstrap.desktopSession.openWithTasks',
    ])
    expect(save).not.toHaveBeenCalled()
    const toggle = view
      .all()
      .find(el => el.props['aria-label'] === 'bootstrap.desktopSession.suppressStartupApps')!
    expect(toggle.props.checked).toBe(false)
    await fire(toggle, 'onChange', true)
    expect(save).toHaveBeenCalledWith('DesktopSession', { SuppressStartupApps: true })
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
