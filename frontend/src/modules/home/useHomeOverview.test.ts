import { afterEach, expect, it, vi } from 'vite-plus/test'

const { fetchOverview, fetchResources } = vi.hoisted(() => ({
  fetchOverview: vi.fn(),
  fetchResources: vi.fn(),
}))

vi.mock('@/api/services/Service', () => ({
  Service: {
    getOverviewApiInfoGetOverviewPost: fetchOverview,
    getHomeResourceStagesApiInfoHomeResourceStagesGet: fetchResources,
  },
}))
vi.mock('@/host/i18n', () => ({ translate: (key: string) => key }))

afterEach(() => vi.unstubAllGlobals())

it('keeps cached resources after a provider failure and refreshes when the provider is absent', async () => {
  const resource = {
    Display: 'LS-6',
    Value: 'LS-6',
    Drop: '2004',
    DropName: 'Records',
    Activity: { Tip: '', StageName: 'Supplies' },
  }
  const previousProxy = {
    LastProxyDate: '2026-12-01',
    ProxyTimes: 1,
    ErrorTimes: 0,
    ErrorInfo: {},
  }
  const nextProxy = { ...previousProxy, ProxyTimes: 2 }
  const setItem = vi.fn()
  vi.stubGlobal('localStorage', {
    getItem: () =>
      JSON.stringify({
        Stage: { Resource: [resource] },
        StageByServer: { Official: { Resource: [resource] } },
        Proxy: { account: previousProxy },
      }),
    setItem,
  })
  vi.stubGlobal('window', {
    electronAPI: { getLogger: () => ({ error: vi.fn() }) },
  })
  fetchOverview.mockResolvedValue({ code: 200, data: { Proxy: { account: nextProxy } } })
  fetchResources
    .mockResolvedValueOnce({ code: 500, message: 'provider failed', data: [] })
    .mockResolvedValueOnce({ code: 200, data: [] })

  const { useHomeOverview } = await import('./useHomeOverview')
  const home = useHomeOverview()
  expect(home.hasSnapshot.value).toBe(true)
  expect(home.resourceData.value).toEqual([resource])

  await home.fetchOverviewData()
  expect(home.error.value).toBe('core.home.overview.networkFailed')
  expect(home.resourceData.value).toEqual([resource])
  expect(home.proxyData.value).toEqual({ account: previousProxy })
  expect(setItem).not.toHaveBeenCalled()

  await home.fetchOverviewData()
  expect(home.error.value).toBe('')
  expect(home.resourceData.value).toEqual([])
  expect(home.proxyData.value).toEqual({ account: nextProxy })
  expect(setItem).toHaveBeenCalledWith(
    'auto-mas.home.overview-cache',
    JSON.stringify({ Stage: { Resource: [] }, Proxy: { account: nextProxy } })
  )
})
