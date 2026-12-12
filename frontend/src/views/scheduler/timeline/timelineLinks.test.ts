import { describe, expect, it } from 'vitest'
import {
  historyLink,
  planFocus,
  queueLink,
  queueRoute,
  readQueueQuery,
  readTimelineQuery,
  timelineRoute,
} from './timelineLinks'

const ID = '2f6c1b9e-5d0a-4c55-9a51-0d2b7a1e9c11'

describe('timeline ↔ queue links', () => {
  it('round-trips a queue and the trigger focus', () => {
    const href = queueLink(ID, 'trigger')
    expect(href).toBe(`#/queue?queue=${ID}&focus=trigger`)
    const query = Object.fromEntries(new URLSearchParams(href.split('?')[1]))
    expect(readQueueQuery(query)).toEqual({ queueId: ID, focus: 'trigger' })
  })

  it('sends plan blocks to the matching settings section', () => {
    expect(planFocus('timed')).toBe('time')
    expect(planFocus('cycle')).toBe('cycle')
    expect(planFocus('startup')).toBe('trigger')
    expect(queueRoute(ID, 'cycle')).toEqual({
      path: '/queue',
      query: { queue: ID, focus: 'cycle' },
    })
    expect(queueRoute(ID)).toEqual({ path: '/queue', query: { queue: ID } })
    for (const focus of ['time', 'cycle'] as const) {
      const query = Object.fromEntries(new URLSearchParams(queueLink(ID, focus).split('?')[1]))
      expect(readQueueQuery(query).focus).toBe(focus)
    }
  })

  it('ignores tampered or repeated query values', () => {
    expect(readQueueQuery({ queue: '<img src=x onerror=alert(1)>', focus: 'x' })).toEqual({
      queueId: null,
      focus: null,
    })
    expect(readQueueQuery({ queue: 'a'.repeat(65) }).queueId).toBeNull()
    expect(readQueueQuery({ queue: [ID, 'other'] }).queueId).toBe(ID)
    expect(readQueueQuery({ queue: null }).queueId).toBeNull()
  })

  it('opens the timeline view only when asked and keeps the queue', () => {
    expect(timelineRoute(ID)).toEqual({
      path: '/scheduler',
      query: { view: 'timeline', queue: ID },
    })
    expect(timelineRoute()).toEqual({ path: '/scheduler', query: { view: 'timeline' } })
    expect(readTimelineQuery({ view: 'timeline', queue: ID })).toEqual({
      timeline: true,
      queueId: ID,
    })
    expect(readTimelineQuery({ view: 'console', queue: ID }).timeline).toBe(false)
  })

  it('opens history on the UTC+4 day the account started, whatever the host zone', () => {
    // 21:00 多伦多（UTC-5）= 次日 02:00 UTC = 06:00 UTC+4：归档在次日
    expect(historyLink(Date.parse('2026-12-07T21:00:00-05:00'), '主号')).toBe(
      `#/history?date=2026-12-08&user=${encodeURIComponent('主号')}`
    )
    // 02:00 北京（UTC+8）= 前一日 22:00 UTC+4：归档在前一天
    expect(historyLink(Date.parse('2026-12-08T02:00:00+08:00'))).toBe('#/history?date=2026-12-07')
  })
})
