import { describe, expect, it } from 'vite-plus/test'
import type { SchedulerTaskTree } from '@/api'
import { projectTaskTree } from '@/core/tasks/taskTreeProjection'
import type { WSTaskScriptInfoData } from '@/core/websocket/types'
import {
  computeActiveTaskProgress,
  isLiveTaskDockActive,
  isTerminalTaskStatus,
  projectActiveTaskDock,
  resolveConnectionDescriptor,
} from './sidebarStatusDockModel'

const makeScript = (
  overrides: Partial<WSTaskScriptInfoData> = {}
): WSTaskScriptInfoData => ({
  script_id: 'run-1',
  config_id: 'cfg-1',
  name: 'MAA 明日方舟',
  status: '等待',
  current: false,
  currentUserName: undefined,
  userList: [],
  ...overrides,
})

describe('sidebarStatusDockModel', () => {
  it('按连接状态映射本地化键，无任务非在线态不重复徽章或说明，仅 superseded 附带额外原因', () => {
    expect(resolveConnectionDescriptor('open')).toEqual({
      tone: 'online',
      labelKey: 'core.comp.scheduler',
      badgeKey: 'bootstrap.uiEnhance.wsConnected',
      extraDetailKey: null,
    })
    expect(resolveConnectionDescriptor('connecting')).toEqual({
      tone: 'connecting',
      labelKey: 'bootstrap.uiEnhance.wsConnecting',
      badgeKey: null,
      extraDetailKey: null,
    })
    expect(resolveConnectionDescriptor('reconnecting')).toEqual({
      tone: 'connecting',
      labelKey: 'bootstrap.uiEnhance.wsReconnecting',
      badgeKey: null,
      extraDetailKey: null,
    })
    expect(resolveConnectionDescriptor('closed')).toEqual({
      tone: 'offline',
      labelKey: 'bootstrap.uiEnhance.wsOffline',
      badgeKey: null,
      extraDetailKey: null,
    })
    expect(resolveConnectionDescriptor('idle')).toEqual({
      tone: 'offline',
      labelKey: 'bootstrap.uiEnhance.wsOffline',
      badgeKey: null,
      extraDetailKey: null,
    })
    expect(resolveConnectionDescriptor('superseded')).toEqual({
      tone: 'offline',
      labelKey: 'bootstrap.uiEnhance.wsOffline',
      badgeKey: null,
      extraDetailKey: 'bootstrap.uiEnhance.wsSuperseded',
    })
  })

  it('仅在线且存在活跃任务时展示实时进度，断线/重连/被接管时优先回落到连接状态', () => {
    expect(isLiveTaskDockActive('open', 1)).toBe(true)
    expect(isLiveTaskDockActive('open', 0)).toBe(false)
    expect(isLiveTaskDockActive('connecting', 1)).toBe(false)
    expect(isLiveTaskDockActive('reconnecting', 2)).toBe(false)
    expect(isLiveTaskDockActive('closed', 1)).toBe(false)
    expect(isLiveTaskDockActive('idle', 1)).toBe(false)
    expect(isLiveTaskDockActive('superseded', 1)).toBe(false)
  })

  it('优先使用 taskTreeProjection 投影的 current 与 currentUserName，切换多账号时准确跟随', () => {
    const task = {
      taskName: '日常队列',
      scripts: [],
      taskInfo: [
        makeScript({
          script_id: 'run-1',
          name: 'MAA 官服',
          status: '完成',
          current: false,
          userList: [
            { user_id: 'u1', config_id: 'c1', name: '博士一号', status: '完成' },
          ],
        }),
        makeScript({
          script_id: 'run-2',
          name: 'BetterGI 原神',
          status: '运行',
          current: true,
          currentUserName: '旅行者二号',
          userList: [
            { user_id: 'u2', config_id: 'c2', name: '旅行者一号', status: '完成' },
            { user_id: 'u3', config_id: 'c3', name: '旅行者二号', status: '运行' },
            { user_id: 'u4', config_id: 'c4', name: '旅行者三号', status: '等待' },
          ],
        }),
      ],
    }

    const projection = projectActiveTaskDock([task], '调度中心')
    expect(projection.taskName).toBe('BetterGI 原神')
    expect(projection.accountName).toBe('旅行者二号')
    expect(projection.progress).toEqual({ done: 2, total: 4, percent: 50 })
  })

  it('没有运行中或当前账号时隐藏账号名，不误把首条已完成账号当成当前账号', () => {
    const task = {
      taskName: '收尾队列',
      scripts: [],
      taskInfo: [
        makeScript({
          script_id: 'run-1',
          name: 'MAA 官服',
          status: '完成',
          current: false,
          currentUserName: undefined,
          userList: [
            { user_id: 'u1', config_id: 'c1', name: '已完成账号', status: '完成' },
            { user_id: 'u2', config_id: 'c2', name: '已跳过账号', status: '跳过' },
          ],
        }),
      ],
    }

    const projection = projectActiveTaskDock([task], '调度中心')
    expect(projection.taskName).toBe('收尾队列')
    expect(projection.accountName).toBe('')
    expect(projection.progress).toEqual({ done: 2, total: 2, percent: 100 })
  })

  it('将「已取消」及各类终态统一计入进度（含单账号取消和整脚本取消）', () => {
    expect(isTerminalTaskStatus('已取消')).toBe(true)
    expect(isTerminalTaskStatus('完成')).toBe(true)
    expect(isTerminalTaskStatus('跳过')).toBe(true)
    expect(isTerminalTaskStatus('异常')).toBe(true)
    expect(isTerminalTaskStatus('代理异常')).toBe(true)
    expect(isTerminalTaskStatus('运行')).toBe(false)
    expect(isTerminalTaskStatus('等待')).toBe(false)

    const progress = computeActiveTaskProgress([
      {
        taskInfo: [
          makeScript({
            script_id: 'run-1',
            status: '运行',
            userList: [
              { user_id: 'u1', config_id: 'c1', name: '账号A', status: '完成' },
              { user_id: 'u2', config_id: 'c2', name: '账号B', status: '已取消' },
              { user_id: 'u3', config_id: 'c3', name: '账号C', status: '运行' },
            ],
          }),
          makeScript({
            script_id: 'run-2',
            status: '已取消',
            userList: [
              { user_id: 'u4', config_id: 'c4', name: '账号D', status: '等待' },
              { user_id: 'u5', config_id: 'c5', name: '账号E', status: '等待' },
            ],
          }),
          makeScript({
            script_id: 'run-3',
            status: '已取消',
            userList: [],
          }),
        ],
      },
    ])

    expect(progress).toEqual({ done: 5, total: 6, percent: 83 })
  })

  it('串联 projectTaskTree：上一托管保留旧账号索引、当前托管等待无账号时不串号，随后切到新托管账号并按队列汇总进度', () => {
    const buildTree = (bRunning: boolean): SchedulerTaskTree => ({
      current: { index: 'script-b' },
      scripts: {
        order: [
          { uid: 'script-a', type: 'script' },
          { uid: 'script-b', type: 'script' },
        ],
        data: {
          'script-a': {
            info: { script_id: 'cfg-a', name: '托管 A', status: '完成' },
            current: { index: 'user-a' },
            users: {
              order: [{ uid: 'user-a', type: 'user' }],
              data: {
                'user-a': { info: { user_id: 'u-a', name: 'A-user', status: '完成' } },
              },
            },
          },
          'script-b': {
            info: { script_id: 'cfg-b', name: '托管 B', status: bRunning ? '运行' : '等待' },
            current: { index: bRunning ? 'user-b' : null },
            users: {
              order: [{ uid: 'user-b', type: 'user' }],
              data: {
                'user-b': {
                  info: {
                    user_id: 'u-b',
                    name: 'B-user',
                    status: bRunning ? '运行' : '等待',
                  },
                },
              },
            },
          },
        },
      },
    })

    // 阶段 1：A 已完成但仍保留 current.index='user-a'，B 为当前托管且处于等待、无当前账号
    const waitingProjection = projectActiveTaskDock(
      [{ taskName: '多托管队列', scripts: [], taskInfo: projectTaskTree(buildTree(false)) }],
      '调度中心'
    )
    expect(waitingProjection).toEqual({
      taskName: '托管 B',
      accountName: '',
      progress: { done: 1, total: 2, percent: 50 },
    })

    // 阶段 2：B 开始执行 user-b，账号名从空切换到 B-user，进度仍按整条队列汇总
    const runningProjection = projectActiveTaskDock(
      [{ taskName: '多托管队列', scripts: [], taskInfo: projectTaskTree(buildTree(true)) }],
      '调度中心'
    )
    expect(runningProjection).toEqual({
      taskName: '托管 B',
      accountName: 'B-user',
      progress: { done: 1, total: 2, percent: 50 },
    })
  })
})
