import type { LocationQuery, RouteLocationRaw } from 'vue-router'

/**
 * 时间轴与调度队列之间的跳转地址。走哈希路由，桌面端和浏览器远程入口通用；
 * 只带队列 ID 和要定位的区域，读取时逐项校验，地址栏里的其他内容一律忽略。
 */

/**
 * 调度队列页要滚到的区域：trigger 是定时 / 循环开关所在的触发设置，
 * time 是定时表，cycle 是循环设置（对应开关关着、区域不显示时退回 trigger）。
 */
export type QueueFocus = 'trigger' | 'time' | 'cycle'

const QUEUE_FOCUS: readonly QueueFocus[] = ['trigger', 'time', 'cycle']

/** 计划块对应的设置区域：定时到定时表，循环到循环设置，其他到触发设置。 */
export function planFocus(reason: string): QueueFocus {
  if (reason === 'timed') return 'time'
  if (reason === 'cycle') return 'cycle'
  return 'trigger'
}
/** 队列 ID 是后端生成的 UUID；限定字符和长度，避免把任意文本带进页面状态。 */
const QUEUE_ID = /^[\w-]{1,64}$/

function single(value: LocationQuery[string]): string | null {
  const text = Array.isArray(value) ? value[0] : value
  return typeof text === 'string' ? text : null
}

export function queueLink(queueId: string, focus?: QueueFocus): string {
  const query = new URLSearchParams({ queue: queueId })
  if (focus) query.set('focus', focus)
  return `#/queue?${query}`
}

/** 同一地址的路由位置，供 router.push 使用。 */
export function queueRoute(queueId: string, focus?: QueueFocus): RouteLocationRaw {
  return { path: '/queue', query: focus ? { queue: queueId, focus } : { queue: queueId } }
}

/** 调度中心时间轴页签的路由位置，供 router.push 使用。 */
export function timelineRoute(queueId?: string): RouteLocationRaw {
  return {
    path: '/scheduler',
    query: queueId ? { view: 'timeline', queue: queueId } : { view: 'timeline' },
  }
}

export function readQueueQuery(query: LocationQuery): {
  queueId: string | null
  focus: QueueFocus | null
} {
  const queueId = single(query.queue)
  const focus = single(query.focus)
  return {
    queueId: queueId && QUEUE_ID.test(queueId) ? queueId : null,
    focus: QUEUE_FOCUS.find(item => item === focus) ?? null,
  }
}

/** 历史记录归档用的「游戏日」偏移：后端按 UTC+4 的日期存每个账号的记录。 */
const HISTORY_DAY_OFFSET_MS = 4 * 60 * 60_000

/**
 * 历史记录页的地址：日期取这个账号开始运行时刻在 UTC+4 下的日期（与后端归档一致，
 * 与主机时区无关），带上账号名时直接选中该账号。
 */
export function historyLink(startMs: number, user?: string): string {
  const date = new Date(startMs + HISTORY_DAY_OFFSET_MS).toISOString().slice(0, 10)
  const query = new URLSearchParams({ date })
  if (user) query.set('user', user)
  return `#/history?${query}`
}

/** 调度中心交给时间轴的定位请求；每次跳转是新对象，时间轴据此重新定位。 */
export interface TimelineFocus {
  queueId: string | null
}

export function readTimelineQuery(query: LocationQuery): {
  timeline: boolean
  queueId: string | null
} {
  return {
    timeline: single(query.view) === 'timeline',
    queueId: readQueueQuery(query).queueId,
  }
}
