// @vitest-environment vue-client
import { beforeEach, describe, expect, it, vi } from 'vite-plus/test'
import { defineComponent, h, nextTick } from 'vue'
import { PowerSignal, type QueueConfig_Info } from '@/api'
import { fire, testView } from '../../../../tests/vueRenderer'
import QueueTriggerSettings from './QueueTriggerSettings.vue'

const api = vi.hoisted(() => ({ updateQueue: vi.fn() }))
vi.mock('@/composables/useQueueApi', () => ({ queueApi: api }))
vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }))
vi.mock('ant-design-vue', () => ({ message: { error: vi.fn() } }))
vi.mock('@/components/SettingToggleButton.vue', () => ({
  default: defineComponent({ setup: () => () => h('toggle') }),
}))
vi.mock('@/components/FieldLabelWithHint.vue', () => ({
  default: defineComponent({ setup: () => () => h('label') }),
}))

const flush = async () => {
  for (let i = 0; i < 8; i++) await nextTick()
}

async function mount(info: QueueConfig_Info = {}, supported = true) {
  vi.stubGlobal('window', {
    electronAPI: { desktopSessionSupported: async () => supported },
  })
  const view = testView(
    defineComponent({ setup: () => () => h(QueueTriggerSettings, { queueId: 'q', info }) })
  )
  view.stub({
    AForm: 'form',
    ARow: 'row',
    ACol: 'col',
    AFormItem: 'form-item',
    ASelect: 'select',
    ASelectOption: 'option',
    AInputNumber: 'number',
  })
  view.mount()
  await flush()
  const location = () => view.all().find(el => el.props.id === 'queue-launch-location')!
  const locationHint = () =>
    view.all().find(el => el.props['html-for'] === 'queue-launch-location')!.props.extra
  const after = () => view.all().find(el => el.props['aria-label'] === 'core.queue.afterDone')!
  return { location, locationHint, after }
}

type LocationOption = { value: string; disabled?: boolean }
type ActionOption = { value: PowerSignal; disabled: boolean }

beforeEach(() => {
  api.updateQueue.mockReset().mockResolvedValue({ code: 200 })
})

describe('队列启动桌面', () => {
  it('未保存启动位置时默认跟随，并原样提交用户选择的三种模式', async () => {
    const view = await mount()
    expect(view.location().props.value).toBe('follow')
    expect(view.location().props.options).toMatchObject([
      { value: 'follow', label: 'bootstrap.desktopSession.queueFollowSettings' },
      { value: 'main', label: 'bootstrap.desktopSession.queueMainDesktop' },
      { value: 'desktop', disabled: false },
    ])
    expect(view.locationHint()).toBe('bootstrap.desktopSession.queueFollowHint')
    for (const mode of ['follow', 'main', 'desktop']) {
      await fire(view.location(), 'onChange', mode)
      await flush()
    }
    expect(api.updateQueue.mock.calls.map(([request]) => request)).toEqual(
      ['follow', 'main', 'desktop'].map(ExecutionSession => ({
        queueId: 'q',
        data: { Info: { ExecutionSession } },
      }))
    )
  })

  it('跟随模式带完成后操作时提示整队走主桌面，仍允许保存完成后操作', async () => {
    const view = await mount({ AfterAccomplish: PowerSignal.SHUTDOWN })
    expect(view.location().props.value).toBe('follow')
    expect(view.locationHint()).toBe('bootstrap.desktopSession.queueFollowPowerHint')
    expect(view.location().props.options).toMatchObject([
      { value: 'follow' },
      { value: 'main' },
      { value: 'desktop', disabled: true },
    ])
    expect((view.after().props.options as ActionOption[]).every(option => !option.disabled)).toBe(
      true
    )
    await fire(view.after(), 'onUpdate:value', PowerSignal.REBOOT)
    await fire(view.after(), 'onChange', PowerSignal.REBOOT)
    await flush()
    expect(api.updateQueue).toHaveBeenCalledWith({
      queueId: 'q',
      data: { Info: { AfterAccomplish: PowerSignal.REBOOT } },
    })
  })

  it('显式主桌面保留原值，带完成后操作时不提示取消该操作', async () => {
    const view = await mount({ ExecutionSession: 'main', AfterAccomplish: PowerSignal.SHUTDOWN })
    expect(view.location().props.value).toBe('main')
    expect(view.locationHint()).toBeUndefined()
  })

  it('显式分身保留原值，并继续禁止完成后操作', async () => {
    const view = await mount({ ExecutionSession: 'desktop' })
    expect(view.location().props.value).toBe('desktop')
    expect(view.locationHint()).toBe('bootstrap.desktopSession.queueAutoConnectHint')
    const options = view.after().props.options as ActionOption[]
    expect(options.find(option => option.value === PowerSignal.NO_ACTION)?.disabled).toBe(false)
    expect(
      options
        .filter(option => option.value !== PowerSignal.NO_ACTION)
        .every(option => option.disabled)
    ).toBe(true)
  })

  it('不支持分身的平台仍可选择跟随或主桌面', async () => {
    const view = await mount({}, false)
    const options = view.location().props.options as LocationOption[]
    expect(
      options.filter(option => option.value !== 'desktop').every(option => !option.disabled)
    ).toBe(true)
    expect(options.find(option => option.value === 'desktop')?.disabled).toBe(true)
  })
})
