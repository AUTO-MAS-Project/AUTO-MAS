// @vitest-environment vue-client
import { expect, it, vi } from 'vite-plus/test'
import { nextTick } from 'vue'
import { createI18n } from 'vue-i18n'
import { Service, TaskMode, TaskTriggerReason, type OutBase } from '@/api'
import {
  disposeTaskRuntimeState,
  refreshTaskRuntimeSnapshot,
} from '@/core/tasks/useTaskRuntimeState'
import { dispatchMessage } from '@/core/websocket/subscriptions'
import { WS_TASK_INFO_UPDATED } from '@/core/websocket/types'
import { deferred, fire, testView } from '../../../tests/vueRenderer'
import AutoStartCountdown from './AutoStartCountdown.vue'

const { getRuntimeTasks, stopTask } = vi.hoisted(() => {
  vi.stubGlobal('window', { electronAPI: { getLogger: () => ({ warn: vi.fn(), error: vi.fn() }) } })
  return { getRuntimeTasks: vi.fn(), stopTask: vi.fn() }
})
vi.mock('@/core/tasks/useTaskApi', () => ({ useTaskApi: () => ({ stopTask }) }))
vi.mock('@/core/services/realtimeSnapshotApi', () => ({
  realtimeSnapshotApi: { getRuntimeTasks, getFinishedTasks: async () => ({ tasks: [] }) },
}))
vi.mock('@/core/websocket/connection', () => ({
  connectionState: () => ({ value: 'open' }),
  onConnected: () => () => {},
}))
vi.mock('@/shared/ui/AppModal.vue', async () => {
  const { defineComponent, h } = await import('vue')
  return {
    default: defineComponent({
      props: { open: Boolean, closable: Boolean },
      setup:
        (props, { slots, emit }) =>
        () =>
          props.open
            ? [
                props.closable && h('button', { onClick: () => emit('cancel') }, 'close'),
                slots.default?.(),
              ]
            : null,
    }),
  }
})

it('重连恢复两轮倒计时，立即运行、停止与关闭只操作对应的运行 UUID', async () => {
  vi.stubGlobal('document', { hasFocus: () => true })
  const reply = deferred<OutBase>()
  const finish = vi
    .spyOn(Service, 'finishCountdownApiDispatchCountdownFinishPost')
    .mockReturnValue(reply.promise)
  const deadline = new Date(Date.now() + 30000).toISOString()
  const task = (taskId: string, name: string) => ({
    taskId,
    mode: TaskMode.AUTO_PROXY,
    scripts: [],
    task: {
      info: { name, status: 'pending', trigger: TaskTriggerReason.TIMED },
      current: { countdown_deadline: deadline },
    },
  })
  getRuntimeTasks.mockResolvedValue({ tasks: [task('first', '早班'), task('second', '晚班')] })
  const view = testView(AutoStartCountdown)
  view.app.use(createI18n({ legacy: false, locale: 'zh', missingWarn: false, fallbackWarn: false }))
  view.stub({ 'a-button': 'button' })
  view.mount()
  try {
    await refreshTaskRuntimeSnapshot()
    await nextTick()
    expect(view.text()).toContain('早班')
    const run = view.find('button', 'core.autoStart.run')!
    await fire(run, 'onClick')
    await fire(run, 'onClick')
    expect(finish).toHaveBeenCalledExactlyOnceWith({ taskId: 'first' })
    dispatchMessage({
      id: 'first',
      type: WS_TASK_INFO_UPDATED,
      data: { current: { countdown_deadline: null } },
    })
    await nextTick()
    expect(view.text()).not.toContain('早班')
    expect(view.text()).toContain('晚班')

    // 两次立即运行均未回包时，关闭仍须停止晚班。关闭与跳过共用一次停止请求。
    const stopped = deferred<void>()
    stopTask.mockReturnValueOnce(stopped.promise)
    await fire(view.find('button', 'core.autoStart.run')!, 'onClick')
    expect(finish).toHaveBeenLastCalledWith({ taskId: 'second' })
    const skip = view.find('button', 'core.autoStart.skip')!
    expect(skip.props.disabled).toBe(false)
    await fire(view.find('button', 'close')!, 'onClick')
    expect(stopTask).toHaveBeenCalledExactlyOnceWith('second')
    reply.resolve({ code: 200 })
    await reply.promise
    await nextTick()
    expect(skip.props.disabled).toBe(true)
    await fire(skip, 'onClick')
    expect(stopTask).toHaveBeenCalledTimes(1)
    stopped.resolve()
    await stopped.promise
    dispatchMessage({
      id: 'second',
      type: WS_TASK_INFO_UPDATED,
      data: { info: { status: 'cancelled' }, current: { countdown_deadline: deadline } },
    })
    await nextTick()
    expect(view.text()).not.toContain('晚班')
  } finally {
    view.app.unmount()
    disposeTaskRuntimeState()
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
  }
})
