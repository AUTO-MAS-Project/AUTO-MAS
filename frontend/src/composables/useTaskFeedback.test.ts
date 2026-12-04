import { afterEach, describe, expect, it, vi } from 'vite-plus/test'
import { TaskTriggerReason } from '@/api'
import type { TaskRuntimeEvent, TaskRuntimeState } from './useTaskRuntimeState'

const { translate, te, messageWarning, messageSuccess, messageError, playSound, runtimeListeners } =
  vi.hoisted(() => ({
    translate: vi.fn<(key: string) => string>(key => key),
    te: vi.fn<(key: string) => boolean>(() => false),
    messageWarning: vi.fn(),
    messageSuccess: vi.fn(),
    messageError: vi.fn(),
    playSound: vi.fn(),
    runtimeListeners: new Set<(event: TaskRuntimeEvent) => void | Promise<void>>(),
  }))

vi.mock('@/i18n', () => ({ translate, te }))
vi.mock('ant-design-vue', () => ({
  message: {
    warning: messageWarning,
    success: messageSuccess,
    error: messageError,
  },
  Modal: { error: vi.fn() },
  notification: { info: vi.fn(), warning: vi.fn() },
}))
vi.mock('./useAudioPlayer', () => ({
  useAudioPlayer: () => ({ playSound }),
}))
vi.mock('@/stores/backendI18n', () => ({
  useBackendI18nStore: () => ({ ready: true }),
}))
vi.mock('./useTaskRuntimeState', () => ({
  onTaskRuntimeEvent: (listener: (event: TaskRuntimeEvent) => void | Promise<void>) => {
    runtimeListeners.add(listener)
    return () => {
      runtimeListeners.delete(listener)
    }
  },
}))

function completedState(overrides: Partial<TaskRuntimeState>): TaskRuntimeState {
  return {
    taskId: 'task-1',
    targetId: 'target-1',
    mode: 'AutoProxy',
    scriptId: 'script-1',
    userId: null,
    stopping: false,
    trigger: TaskTriggerReason.MANUAL,
    scripts: [],
    taskInfo: [],
    log: '',
    prefetch: null,
    phase: 'completed',
    taskName: null,
    taskType: null,
    result: '',
    outcome: 'cancelled',
    error: null,
    completedAt: Date.now(),
    ...overrides,
  }
}

describe('resolveTaskNoticeMessage', () => {
  it('词表有 key 时走译文', async () => {
    vi.stubGlobal('window', {
      electronAPI: { getLogger: () => ({ info: vi.fn(), warn: vi.fn(), error: vi.fn() }) },
    })
    translate.mockClear()
    te.mockClear()
    te.mockReturnValueOnce(true)
    translate.mockReturnValueOnce('已翻译的通知')
    const { resolveTaskNoticeMessage } = await import('./useTaskFeedback')
    expect(
      resolveTaskNoticeMessage({
        messageKey: 'core.eventDepotPreview.runtimeUnresolved',
        message: '部分活动选关暂不可用',
      })
    ).toBe('已翻译的通知')
    expect(te).toHaveBeenCalledWith('core.eventDepotPreview.runtimeUnresolved')
    expect(translate).toHaveBeenCalledWith('core.eventDepotPreview.runtimeUnresolved')
    vi.unstubAllGlobals()
  })

  it('缺 key 且有 message 时显示 message，不得出现裸 key', async () => {
    vi.stubGlobal('window', {
      electronAPI: { getLogger: () => ({ info: vi.fn(), warn: vi.fn(), error: vi.fn() }) },
    })
    translate.mockClear()
    te.mockClear()
    te.mockReturnValueOnce(false)
    const key = 'plugins.maa_adapter.edit.maaCultivateMissing'
    const { resolveTaskNoticeMessage } = await import('./useTaskFeedback')
    expect(
      resolveTaskNoticeMessage({
        messageKey: key,
        message: '培养失败：材料不足',
      })
    ).toBe('培养失败：材料不足')
    expect(te).toHaveBeenCalledWith(key)
    expect(translate).not.toHaveBeenCalled()
    vi.unstubAllGlobals()
  })
})

describe('bootstrapTaskFeedback', () => {
  afterEach(() => {
    messageWarning.mockClear()
    messageSuccess.mockClear()
    messageError.mockClear()
    playSound.mockClear()
    vi.unstubAllGlobals()
  })

  it.each(['ScriptConfig', 'ScriptView'] as const)(
    '原生会话 %s 结束时不弹调度台任务已取消或完成提示',
    async mode => {
      vi.stubGlobal('window', {
        electronAPI: { getLogger: () => ({ info: vi.fn(), warn: vi.fn(), error: vi.fn() }) },
      })
      const { bootstrapTaskFeedback, disposeTaskFeedback } = await import('./useTaskFeedback')
      bootstrapTaskFeedback()
      try {
        for (const listener of runtimeListeners) {
          await listener({
            type: 'completed',
            state: completedState({ mode, outcome: 'cancelled' }),
          })
          await listener({ type: 'completed', state: completedState({ mode, outcome: 'success' }) })
        }
        expect(messageWarning).not.toHaveBeenCalled()
        expect(messageSuccess).not.toHaveBeenCalled()
        expect(messageError).not.toHaveBeenCalled()
        expect(playSound).not.toHaveBeenCalled()
      } finally {
        disposeTaskFeedback()
      }
    }
  )

  it('AutoProxy 任务取消时仍提示任务已取消', async () => {
    vi.stubGlobal('window', {
      electronAPI: { getLogger: () => ({ info: vi.fn(), warn: vi.fn(), error: vi.fn() }) },
    })
    const { bootstrapTaskFeedback, disposeTaskFeedback } = await import('./useTaskFeedback')
    bootstrapTaskFeedback()
    try {
      for (const listener of runtimeListeners) {
        await listener({
          type: 'completed',
          state: completedState({ mode: 'AutoProxy', outcome: 'cancelled' }),
        })
      }
      expect(messageWarning).toHaveBeenCalledWith('core.scheduler.toast.taskCancelled')
    } finally {
      disposeTaskFeedback()
    }
  })
})
