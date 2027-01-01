import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import {
  formatBytes,
  formatSpeed,
  taskProgressPercent,
  useDownloadCenterStore,
} from './useDownloadCenter'
import { downloadCenterApi, type DownloadOverviewPayload } from './downloadCenterApi'

function mockOverview(overrides: Partial<DownloadOverviewPayload> = {}): DownloadOverviewPayload {
  return {
    tasks: [
      {
        url: 'https://example.test/maaend.zip',
        key: 'maaend:win-x64',
        identity_type: 'rid',
        identity: 'v3.9.0',
        generation: 'gen1',
        state: 'running',
        path: null,
        error_code: null,
        writer_unconfirmed: false,
        downloaded: 512 * 1024,
        total: 1024 * 1024,
        speed: 1024 * 1024,
        display_name: 'MaaEnd v3.9.0',
        category: 'script',
        priority: 'prefetch',
        mode: 'range_zip',
        engine: 'range_zip',
        active_mirror: 'ghfast',
        rate_limit_kbps: 1024,
        failover_count: 1,
        resumed_bytes: 0,
        saved_bytes: 8 * 1024 * 1024,
        stage_detail: '并发区间拉取',
        trace: ['进入第 2 级：多镜像异步并发 Range ZIP 重建'],
        owners: ['task:demo'],
        updated_at: 100,
      },
    ],
    active_count: 1,
    total_count: 1,
    total_speed: 1024 * 1024,
    rate_limit: {
      enabled: true,
      limit_kbps: 1024,
      active_limit_kbps: 1024,
    },
    mirrors: {
      network_fingerprint: 'direct',
      mirrors: [
        {
          id: 'ghfast',
          name: 'GHFast 镜像',
          category: 'reverse_proxy',
          enabled: true,
          requires_hash: true,
          ttfb_ms: 48,
          ewma_bw_bps: 12 * 1024 * 1024,
          supports_range: true,
          success_rate: 1,
          success_count: 3,
          failure_count: 0,
          circuit_open: false,
          circuit_remaining_s: 0,
          last_reason: '',
          updated_at: 100,
          scores: { range_zip: 92, fluxdown: 95, httpx_full: 94 },
        },
      ],
    },
    storage: {
      cache_bytes: 20 * 1024 * 1024,
      cache_files: 2,
      cache_limit_mb: 1024,
      baseline_bytes: 80 * 1024 * 1024,
      baseline_count: 1,
      baseline_limit_mb: 2048,
      baselines: [],
    },
    ...overrides,
  }
}

describe('useDownloadCenterStore', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.restoreAllMocks()
  })

  it('formats sizes, speeds, and progress percentages cleanly', () => {
    expect(formatBytes(0)).toBe('0 B')
    expect(formatBytes(1536)).toBe('1.5 KB')
    expect(formatBytes(2 * 1024 * 1024)).toBe('2.0 MB')
    expect(formatSpeed(1024 * 1024)).toBe('1.0 MB/s')
    expect(taskProgressPercent({ downloaded: 50, total: 200, state: 'running' })).toBe(25)
    expect(taskProgressPercent({ downloaded: 0, total: 0, state: 'succeeded' })).toBe(100)
  })

  it('loads overview, promotes prefetch tasks, updates rate limits, and probes mirrors', async () => {
    let currentLimit = 1024
    const overviewSpy = vi.spyOn(downloadCenterApi, 'getOverview').mockImplementation(async () => ({
      code: 200,
      status: 'success',
      message: 'ok',
      data: mockOverview({
        rate_limit: {
          enabled: true,
          limit_kbps: currentLimit,
          active_limit_kbps: currentLimit,
        },
      }),
    }))
    const promoteSpy = vi.spyOn(downloadCenterApi, 'promote').mockResolvedValue({
      code: 200,
      status: 'success',
      message: 'ok',
      data: null,
    })
    const limitSpy = vi.spyOn(downloadCenterApi, 'updateRateLimit').mockImplementation(
      async (enabled, limitKbps) => {
        currentLimit = limitKbps
        return {
          code: 200,
          status: 'success',
          message: 'ok',
          data: { enabled, limit_kbps: limitKbps, active_limit_kbps: enabled ? limitKbps : 0 },
        }
      }
    )
    const probeSpy = vi.spyOn(downloadCenterApi, 'probeMirrors').mockResolvedValue({
      code: 200,
      status: 'success',
      message: 'ok',
      data: {
        results: [],
        status: mockOverview().mirrors,
      },
    })

    const store = useDownloadCenterStore()
    await store.refresh()

    expect(overviewSpy).toHaveBeenCalledTimes(1)
    expect(store.activeCount).toBe(1)
    expect(store.aggregatePercent).toBe(50)
    expect(store.hasThrottledPrefetch).toBe(true)
    expect(store.mirrors).toHaveLength(1)

    await store.promoteTask(store.tasks[0]!)
    expect(promoteSpy).toHaveBeenCalledWith({ key: 'maaend:win-x64', url: 'https://example.test/maaend.zip' })

    await store.saveRateLimit(true, 2048)
    expect(limitSpy).toHaveBeenCalledWith(true, 2048)
    expect(store.rateLimit.limit_kbps).toBe(2048)

    await store.probeMirrors()
    expect(probeSpy).toHaveBeenCalledWith(true)
  })
})
