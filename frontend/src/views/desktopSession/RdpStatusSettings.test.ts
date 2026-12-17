// @vitest-environment vue-client
import { expect, it, vi } from 'vite-plus/test'
import { defineComponent, h } from 'vue'
import { createI18n } from 'vue-i18n'
import messages from '../../../electron/services/desktopSessionMessages.json'
import { fire, testView } from '../../../tests/vueRenderer'
import RdpStatusSettings from './RdpStatusSettings.vue'

vi.mock('@/components/ui/SettingRow.vue', () => ({
  default: defineComponent(
    (_, { slots }) =>
      () =>
        h('section', slots.default?.())
  ),
}))

it('外部归属通过，但不提供可触发的还原动作或掩盖监听结果', async () => {
  const read = vi.fn().mockResolvedValue({
    ownership: 'external',
    service: 'running',
    listener: 'not-listening',
  })
  vi.stubGlobal('window', {
    electronAPI: { desktopSessionSupported: async () => true, desktopReadRdpStatus: read },
  })
  const view = testView(defineComponent(() => () => h(RdpStatusSettings, { active: true })))
  view.app.use(
    createI18n({
      legacy: false,
      locale: 'zh-CN',
      messages: { 'zh-CN': { bootstrap: { desktopSession: messages['zh-CN'] } } },
    })
  )
  view.stub({ 'a-space': 'space', 'a-tag': 'tag', 'a-button': 'button' })
  view.mount()
  try {
    await vi.waitFor(() => expect(view.find('tag', '通过（由其他应用接管）')).toBeDefined())
    expect(view.find('button', '还原 RDP')?.props.disabled).toBe(true)
    expect(view.text()).toContain('未检测到监听')
    expect(view.text()).toContain('AUTO-MAS 无法替它还原')

    read.mockResolvedValueOnce({ ownership: 'unknown', service: 'unknown', listener: 'unknown' })
    await fire(view.find('button', '重新检测')!, 'onClick')
    await vi.waitFor(() => expect(view.text()).toContain('无法确认 RDP 当前归属，暂不可恢复。'))
    expect(view.find('tag', '通过（由其他应用接管）')).toBeUndefined()
    expect(view.find('button', '还原 RDP')?.props.disabled).toBe(true)
    expect(view.text()).not.toContain('AUTO-MAS 无法替它还原')

    read.mockResolvedValueOnce({ ownership: 'windows', service: 'running', listener: 'listening' })
    await fire(view.find('button', '重新检测')!, 'onClick')
    await vi.waitFor(() => expect(view.text()).toContain('当前版本只提供状态检测'))
    expect(view.text()).not.toContain('无法确认 RDP 当前归属')
    expect(view.find('button', '还原 RDP')?.props.disabled).toBe(true)

    read.mockRejectedValueOnce(new Error('offline'))
    await fire(view.find('button', '重新检测')!, 'onClick')
    await vi.waitFor(() => expect(view.text()).toContain('未能获取 RDP 状态'))
    expect(view.text()).toContain('未取得检测结果，无法判断 RDP 归属。')
    expect(view.find('tag', '通过（由其他应用接管）')).toBeUndefined()
    expect(view.find('button', '还原 RDP')?.props.disabled).toBe(true)
  } finally {
    view.app.unmount()
    vi.unstubAllGlobals()
  }
})
