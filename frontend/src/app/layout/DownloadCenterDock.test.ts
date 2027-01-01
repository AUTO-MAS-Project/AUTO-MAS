// @vitest-environment vue-client
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vite-plus/test'
import { h, reactive } from 'vue'
import { fire, testView } from '../../../tests/vueRenderer'
import { downloadCenterApi } from '@/core/download/downloadCenterApi'

const mockRoute = reactive({ path: '/home' })
const pushSpy = vi.fn()

vi.mock('vue', async importOriginal => {
  const actual = await importOriginal<typeof import('vue')>()
  return {
    ...actual,
    Transition: (_props: unknown, { slots }: { slots: { default?: () => unknown } }) =>
      slots.default?.(),
  }
})
vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }))
vi.mock('vue-router', () => ({
  useRoute: () => mockRoute,
  useRouter: () => ({ push: pushSpy }),
}))
vi.mock('@/shared/ui', () => ({
  StatusChip: (_props: unknown, { slots }: { slots: { default?: () => unknown } }) =>
    slots.default?.(),
}))
vi.mock('@ant-design/icons-vue', () => {
  const icon = () => null
  return {
    ArrowRightOutlined: icon,
    CloseOutlined: icon,
    CloudDownloadOutlined: icon,
    RocketOutlined: icon,
    StopOutlined: icon,
  }
})

describe('DownloadCenterDock', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    mockRoute.path = '/home'
    pushSpy.mockReset()
    vi.restoreAllMocks()
  })

  it('auto-hides when idle and shows draggable status-only dock when tasks are active', async () => {
    const overviewSpy = vi.spyOn(downloadCenterApi, 'getOverview').mockResolvedValue({
      code: 200,
      status: 'success',
      message: 'ok',
      data: {
        tasks: [],
        active_count: 0,
        total_count: 0,
        total_speed: 0,
        rate_limit: { enabled: true, limit_kbps: 1024, active_limit_kbps: 1024 },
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
      },
    })

    const { default: DownloadCenterDock } = await import('./DownloadCenterDock.vue')
    const pinia = createPinia()
    setActivePinia(pinia)
    const view = testView(() => h(DownloadCenterDock))
    view.app.use(pinia)
    view.stub({
      'a-button': 'button',
      'a-progress': 'div',
      'a-tooltip': 'span',
    })
    try {
      view.mount()
      await vi.waitFor(() => expect(overviewSpy).toHaveBeenCalled())
      // 空闲时默认隐藏
      expect(view.all().find(el => el.props['data-testid'] === 'download-center-fab')).toBeUndefined()

      // 有活跃任务时自动浮现，点开显示下载状态并可跳转到完整下载管理页
      const activeTask = {
        url: 'https://example.test/maaend.zip',
        key: 'maaend:win-x64',
        identity_type: 'rid' as const,
        identity: 'v3.9.0',
        generation: 'g1',
        state: 'running' as const,
        path: null,
        error_code: null,
        writer_unconfirmed: false,
        downloaded: 2 * 1024 * 1024,
        total: 4 * 1024 * 1024,
        speed: 1024 * 1024,
        display_name: 'MaaEnd v3.9.0',
        category: 'script',
        priority: 'prefetch' as const,
        mode: 'range_zip' as const,
        engine: 'range_zip',
        active_mirror: 'ghfast',
        rate_limit_kbps: 1024,
        failover_count: 0,
        resumed_bytes: 0,
        saved_bytes: 0,
        stage_detail: '',
        trace: [],
        owners: ['task:1'],
        updated_at: 10,
      }
      overviewSpy.mockResolvedValue({
        code: 200,
        status: 'success',
        message: 'ok',
        data: {
          tasks: [activeTask],
          active_count: 1,
          total_count: 1,
          total_speed: 1024 * 1024,
          rate_limit: { enabled: true, limit_kbps: 1024, active_limit_kbps: 1024 },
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
        },
      })

      const { useDownloadCenterStore } = await import('@/core/download/useDownloadCenter')
      const store = useDownloadCenterStore()
      await store.refresh()

      await vi.waitFor(() => {
        expect(view.all().find(el => el.props['data-testid'] === 'download-center-fab')).toBeDefined()
      })
      const fab = view.all().find(el => el.props['data-testid'] === 'download-center-fab')!
      await fire(fab, 'onClick')
      await vi.waitFor(() => {
        expect(view.all().find(el => el.props['data-testid'] === 'download-center-panel')).toBeDefined()
      })
      expect(view.text()).toContain('MaaEnd v3.9.0')

      const link = view
        .all()
        .find(el => el.tag === 'button' && view.text(el).includes('core.downloadCenter.openFullCenter'))
      expect(link).toBeDefined()
      await fire(link!, 'onClick')
      expect(pushSpy).toHaveBeenCalledWith('/downloads')

      // 进入 /downloads 完整页时悬浮胶囊自动隐藏
      mockRoute.path = '/downloads'
      await vi.waitFor(() => {
        expect(view.all().find(el => el.props['data-testid'] === 'download-center-fab')).toBeUndefined()
      })
    } finally {
      view.app.unmount()
    }
  })
})
