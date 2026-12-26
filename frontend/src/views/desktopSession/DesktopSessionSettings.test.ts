// @vitest-environment vue-client
import { expect, it, vi } from 'vite-plus/test'
import { defineComponent, h } from 'vue'
import { message } from 'ant-design-vue'
import { saveConfig } from '@/utils/config'
import { testView, fire } from '../../../tests/vueRenderer'
import DesktopSessionSettings from './DesktopSessionSettings.vue'

vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }))
vi.mock('ant-design-vue', () => ({ message: { error: vi.fn(), info: vi.fn(), success: vi.fn() } }))
vi.mock('@/utils/config', () => ({
  getConfig: async () => ({
    desktopSessionResolution: '1440p',
    desktopSessionMinimizeToTray: true,
    desktopSessionQueueIds: ['legacy'],
  }),
  saveConfig: vi.fn(async () => true),
}))
vi.mock('@/components/ui/SettingRow.vue', () => ({
  default: defineComponent(
    (_, { slots }) =>
      () =>
        h('row', slots.default?.())
  ),
}))
function mountSettings(api: Record<string, unknown>) {
  vi.stubGlobal(
    'window',
    Object.assign(new EventTarget(), {
      electronAPI: {
        desktopSessionSupported: async () => true,
        localRdp: async () => ({ enabled: true, session: 'none' }),
        ...api,
      },
    })
  )
  const view = testView(defineComponent(() => () => h(DesktopSessionSettings, { active: true })))
  view.stub({
    'a-alert': 'alert',
    'a-select': 'select',
    'a-button': 'button',
    'a-switch': 'switch',
  })
  view.mount()
  return view
}

it('旧偏好不再显示，打开分身只传分辨率，不派发历史任务', async () => {
  const desktopSessionOpen = vi.fn()
  const desktopSessionLogout = vi.fn()
  const view = mountSettings({ desktopSessionOpen, desktopSessionLogout })
  try {
    const open = () => view.find('button', 'bootstrap.desktopSession.open')!
    await vi.waitFor(() => expect(open()?.props.disabled).toBe(false))
    expect(view.find('switch')).toBeUndefined()
    expect(view.all().filter(el => el.tag === 'select')).toHaveLength(1)
    const select = view.find('select')!
    expect(select.props.value).toBe('1440p')
    expect(
      view
        .all(view.find('footer'))
        .filter(el => el.tag === 'button')
        .map(el => view.text(el))
    ).toEqual(['bootstrap.desktopSession.clearCredentials', 'bootstrap.desktopSession.open'])
    await fire(select, 'onChange', 'primary')
    expect(saveConfig).toHaveBeenCalledWith({ desktopSessionResolution: 'primary' })
    await fire(open(), 'onClick')
    expect(desktopSessionOpen).toHaveBeenCalledWith({ resolution: 'primary', queueIds: [] })
    expect(desktopSessionLogout).not.toHaveBeenCalled()
  } finally {
    view.app.unmount()
    vi.unstubAllGlobals()
  }
})

it('反馈已保存登录方式的清除结果', async () => {
  const desktopSessionClearCredentials = vi
    .fn()
    .mockResolvedValueOnce({ cleared: true })
    .mockResolvedValueOnce({ cleared: false })
  const view = mountSettings({ desktopSessionClearCredentials })
  try {
    const button = () => view.find('button', 'bootstrap.desktopSession.clearCredentials')!
    await vi.waitFor(() => expect(button().props.disabled).toBe(false))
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
