import { createPinia, setActivePinia } from 'pinia'
import { effectScope, nextTick } from 'vue'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { useDownloadCenterStore, useRateLimitDraft } from './useDownloadCenter'
import { downloadCenterApi, type DownloadOverviewPayload } from './downloadCenterApi'

function overviewWithRateLimit(enabled: boolean, limitKbps: number): DownloadOverviewPayload {
  return {
    tasks: [],
    active_count: 0,
    total_count: 0,
    total_speed: 0,
    rate_limit: {
      enabled,
      limit_kbps: limitKbps,
      active_limit_kbps: enabled ? limitKbps : 0,
    },
    mirrors: { network_fingerprint: 'direct', mirrors: [] },
    storage: {
      cache_bytes: 0,
      cache_files: 0,
      cache_limit_mb: 1024,
      baseline_bytes: 0,
      baseline_count: 0,
      baseline_limit_mb: 2048,
      baselines: [],
    },
  }
}

describe('useRateLimitDraft 与限速持久化', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.restoreAllMocks()
  })

  it('编辑中的自定义限速不会被周期轮询覆盖，仅在草稿干净或确认保存后回填', async () => {
    let serverLimit = 1024
    vi.spyOn(downloadCenterApi, 'getOverview').mockImplementation(async () => ({
      code: 200,
      status: 'success',
      message: 'ok',
      data: overviewWithRateLimit(true, serverLimit),
    }))
    vi.spyOn(downloadCenterApi, 'updateRateLimit').mockImplementation(async (enabled, kbps) => {
      serverLimit = kbps
      return {
        code: 200,
        status: 'success',
        message: 'ok',
        data: { enabled, limit_kbps: kbps, active_limit_kbps: enabled ? kbps : 0 },
      }
    })

    const store = useDownloadCenterStore()
    await store.refresh()

    const scope = effectScope()
    const draft = scope.run(() => useRateLimitDraft(store))!
    try {
      expect(draft.draftKbps.value).toBe(1024)

      // 用户输入自定义值后，即便后端轮询返回旧值或其它值，也不得覆盖编辑中的草稿
      draft.updateDraftKbps(768)
      expect(draft.isKbpsDirty.value).toBe(true)

      await store.refresh()
      await nextTick()
      expect(draft.draftKbps.value).toBe(768)

      serverLimit = 2048
      await store.refresh()
      await nextTick()
      expect(draft.draftKbps.value).toBe(768)

      // 点击应用并确认保存成功后，清空脏标记并恢复随服务端同步
      expect(await draft.applyCustom()).toBe(true)
      expect(draft.isKbpsDirty.value).toBe(false)
      expect(draft.draftKbps.value).toBe(768)
      expect(store.rateLimit.limit_kbps).toBe(768)

      serverLimit = 4096
      await store.refresh()
      await nextTick()
      expect(draft.draftKbps.value).toBe(4096)
    } finally {
      scope.stop()
    }
  })

  it('后端保存限速失败时返回 false、保留未提交草稿且回滚开关状态', async () => {
    vi.spyOn(downloadCenterApi, 'getOverview').mockResolvedValue({
      code: 200,
      status: 'success',
      message: 'ok',
      data: overviewWithRateLimit(true, 1024),
    })
    vi.spyOn(downloadCenterApi, 'updateRateLimit').mockResolvedValue({
      code: 500,
      status: 'error',
      message: '保存预下载限速配置失败: disk full',
      data: { enabled: true, limit_kbps: 1024, active_limit_kbps: 1024 },
    })

    const store = useDownloadCenterStore()
    await store.refresh()

    const scope = effectScope()
    const draft = scope.run(() => useRateLimitDraft(store))!
    try {
      draft.updateDraftKbps(3333)
      expect(await draft.applyCustom()).toBe(false)
      expect(store.lastError).toContain('disk full')
      expect(store.rateLimit.limit_kbps).toBe(1024)
      expect(draft.draftKbps.value).toBe(3333)
      expect(draft.isKbpsDirty.value).toBe(true)

      expect(await draft.toggleEnabled(false)).toBe(false)
      expect(draft.draftEnabled.value).toBe(true)
    } finally {
      scope.stop()
    }
  })
})
