// @vitest-environment vue-client
import { expect, it, vi } from 'vite-plus/test'
import { defineComponent, h } from 'vue'
import type { QueueConfig } from '@/api'
import { testView } from '../../../../tests/vueRenderer'
import type { QueueTimeSet } from '../useQueueTimeSets'
import QueueTimelineNote from './QueueTimelineNote.vue'

const words = vi.hoisted(() => [] as string[])
vi.mock('vue-i18n', () => ({
  useI18n: () => ({
    t: (key: string, named: Record<string, unknown> = {}) => {
      words.push([key.split('.').at(-1), ...Object.values(named)].join(' '))
      return key
    },
  }),
}))

function notesOf(
  queue: QueueConfig,
  timeSets: QueueTimeSet[] = [],
  more: Record<string, QueueConfig> = {}
) {
  words.length = 0
  const queues = { front: { Info: { Name: '前一条' } }, own: queue, ...more }
  const view = testView(
    defineComponent(() => () => h(QueueTimelineNote, { queue, queues, timeSets }))
  )
  view.mount()
  view.app.unmount()
  return [...words]
}

it('停用、接在后面、只跑一次各写一句，一般的队列不写', () => {
  const time = { id: 't', time: '08:30', enabled: true, days: [], once: null }
  expect(notesOf({ Info: { TimeEnabled: true } }, [time])).toEqual([])
  expect(notesOf({ Info: { PausedTriggers: ['Time'] } })).toEqual(['paused'])
  // 手机上没有新版可切
  vi.stubGlobal('navigator', { userAgent: 'Android 16 Chrome Mobile' })
  expect(notesOf({ Info: { PausedTriggers: ['Time'] } })).toEqual(['pausedPhone'])
  vi.unstubAllGlobals()
  expect(notesOf({ Info: { FollowQueueId: 'front', FollowMinutes: 15 } })).toEqual([
    'follow 前一条 15',
  ])
  expect(notesOf({ Info: { TimeEnabled: true } }, [time, { ...time, once: '2026-12-28' }])).toEqual(
    ['once 08:30 2026-12-28']
  )
})

it('后面接着别的，说清删了这条会怎样；紧接着的不写隔 0 分钟', () => {
  const behind = { Info: { Name: '后一条', FollowQueueId: 'own' } }
  expect(notesOf({ Info: {} }, [], { behind })).toEqual(['followed 后一条'])
  expect(notesOf({ Info: { FollowQueueId: 'front', FollowMinutes: 0 } })).toEqual([
    'followNow 前一条 0',
  ])
})

it('前一条已经删了的不写接在谁后面', () => {
  expect(notesOf({ Info: { FollowQueueId: 'gone', FollowMinutes: 15 } })).toEqual([])
})
