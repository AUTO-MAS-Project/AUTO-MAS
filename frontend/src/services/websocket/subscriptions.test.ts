import { beforeEach, describe, expect, it, vi } from 'vite-plus/test'

import type { WSEnvelope, WSJsonObject } from './types'

const logger = {
  debug: vi.fn(),
  info: vi.fn(),
  warn: vi.fn(),
  error: vi.fn(),
}

vi.stubGlobal('window', {
  electronAPI: {
    getLogger: () => logger,
  },
})

const loadSubscriptions = async () => {
  vi.resetModules()
  return await import('./subscriptions')
}

const envelope = (id: string, type: string, data: WSJsonObject = {}): WSEnvelope<WSJsonObject> => ({
  id,
  type,
  data,
})

describe('websocket subscriptions', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('routes messages by id + type', async () => {
    const { subscribe, unsubscribe, dispatchMessage } = await loadSubscriptions()
    const handler = vi.fn()
    const subscription = subscribe({ id: 'task-1', type: 'task.notice' }, handler)

    dispatchMessage(envelope('task-1', 'task.notice'))
    dispatchMessage(envelope('task-2', 'task.notice'))
    dispatchMessage(envelope('task-1', 'task.completed'))

    expect(handler).toHaveBeenCalledExactlyOnceWith(envelope('task-1', 'task.notice'))
    unsubscribe(subscription)
    expect(dispatchMessage(envelope('task-1', 'task.notice'))).toBe(false)
    expect(handler).toHaveBeenCalledTimes(1)
    const good = vi.fn()
    subscribe({ id: 'Main', type: 'test.event' }, () => {
      throw new Error('boom')
    })
    subscribe({ id: 'Main', type: 'test.event' }, good)

    expect(dispatchMessage(envelope('Main', 'test.event'))).toBe(true)
    expect(good).toHaveBeenCalledTimes(1)
  })
})
