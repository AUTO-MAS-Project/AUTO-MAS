import { afterEach, describe, expect, it, vi } from 'vite-plus/test'
import { effectScope } from 'vue'

import {
  REVERSE1999_CONTENT_URL,
  REVERSE1999_SCHEDULE_URL,
  mergeReverse1999Data,
} from './reverse1999Activity'

const SCHEDULE = {
  '3.0': {
    version_name: '行于漫漫长路上',
    start_time: 1750903200000,
    end_time: 1754513999000,
    combat: { start_time: 1750903200000, end_time: 1754254799000 },
    're-release': {
      start_time: 1753390800000,
      end_time: 1754254799000,
      content: '3.0@os',
    },
  },
  '3.1': {
    version_name: '长夜鸣笛',
    start_time: 1799114400000,
    end_time: 1803070799000,
    combat: { start_time: 1799114400000, end_time: 1803070799000 },
    anecdote: { start_time: 1799355600000, end_time: 1799960399000 },
    're-release': { start_time: 1800824400000, end_time: 1801429199000 },
  },
}

const CONTENT = {
  '3.0': {
    activity: {
      combat: { event_type: 'MainStory' },
    },
  },
  '3.0@os': {
    activity: {
      're-release': { name: ['圣火纪行：东区黎明'] },
    },
  },
  '3.1': {
    activity: {
      combat: { event_type: 'SideStory' },
      're-release': {
        name: ['飞驰！明日之城', '飛馳！明日之城', 'Floor it! To the Golden City'],
        override: { JudgeDuringRe_release: { next: [] } },
      },
    },
  },
}

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

describe('mergeReverse1999Data', () => {
  it('按档期时间窗和内容层名称合成旧结构的活动列表', () => {
    const merged = mergeReverse1999Data(SCHEDULE, CONTENT)

    expect(Object.keys(merged)).toEqual(['3.0', '3.1'])
    expect(merged['3.0'].activity).toEqual({
      combat: {
        event_type: 'MainStory',
        name: '主线活动',
        start_time: 1750903200000,
        end_time: 1754254799000,
      },
      're-release': {
        name: '圣火纪行：东区黎明',
        start_time: 1753390800000,
        end_time: 1754254799000,
      },
    })
    expect(merged['3.1'].activity).toEqual({
      combat: {
        event_type: 'SideStory',
        name: '限时活动',
        start_time: 1799114400000,
        end_time: 1803070799000,
      },
      anecdote: {
        name: '轶事活动',
        start_time: 1799355600000,
        end_time: 1799960399000,
      },
      're-release': {
        name: '飞驰！明日之城',
        start_time: 1800824400000,
        end_time: 1801429199000,
      },
    })
  })

  it('顶层不是对象时直接报错而不是静默返回空数据', () => {
    expect(() => mergeReverse1999Data([], CONTENT)).toThrow()
    expect(() => mergeReverse1999Data(SCHEDULE, null)).toThrow()
  })
})

describe('useReverse1999ActivitySource', () => {
  it('同时请求档期层与内容层并生成概览', async () => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date('2027-01-10T12:00:00+08:00'))
    const fetchMock = vi.fn(async (url: string) => {
      if (url === REVERSE1999_SCHEDULE_URL)
        return { ok: true, status: 200, json: async () => SCHEDULE }
      if (url === REVERSE1999_CONTENT_URL)
        return { ok: true, status: 200, json: async () => CONTENT }
      throw new Error('unexpected url ' + url)
    })
    vi.stubGlobal('fetch', fetchMock)
    vi.stubGlobal('localStorage', { getItem: () => null, setItem: vi.fn() })
    vi.stubGlobal('window', {
      setTimeout,
      clearTimeout,
      electronAPI: { getLogger: () => ({ warn: vi.fn(), error: vi.fn() }) },
    })

    const { useReverse1999ActivitySource } = await import('./useReverse1999ActivitySource')
    const scope = effectScope()
    const source = scope.run(useReverse1999ActivitySource)!
    try {
      await source.refresh()
    } finally {
      scope.stop()
    }

    expect(fetchMock.mock.calls.map(call => call[0])).toEqual([
      REVERSE1999_SCHEDULE_URL,
      REVERSE1999_CONTENT_URL,
    ])
    expect(source.overview.value.Available).toBe(true)
    expect(source.overview.value.versionName).toBe('长夜鸣笛')
    expect(source.overview.value.activities.map(item => item.name)).toEqual([
      '限时活动',
      '轶事活动',
      '飞驰！明日之城',
    ])
  })

  it('旧结构快照仍可恢复', async () => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date('2027-01-10T12:00:00+08:00'))
    vi.stubGlobal('localStorage', {
      getItem: () =>
        JSON.stringify({
          versionId: 'old',
          data: {
            old: {
              version_name: '旧版本',
              start_time: 1799114400000,
              end_time: 1803070799000,
              activity: {
                combat: {
                  name: '旧活动',
                  event_type: 'MainStory',
                  start_time: 1799114400000,
                  end_time: 1803070799000,
                },
              },
            },
          },
        }),
      setItem: vi.fn(),
    })
    vi.stubGlobal('window', {
      setTimeout,
      clearTimeout,
      electronAPI: { getLogger: () => ({ warn: vi.fn(), error: vi.fn() }) },
    })

    const { useReverse1999ActivitySource } = await import('./useReverse1999ActivitySource')
    const scope = effectScope()
    const source = scope.run(useReverse1999ActivitySource)!
    scope.stop()

    expect(source.overview.value.Available).toBe(true)
    expect(source.overview.value.versionName).toBe('旧版本')
    expect(source.overview.value.activities[0]).toMatchObject({
      name: '旧活动',
      description: '主线活动',
    })
  })
})
