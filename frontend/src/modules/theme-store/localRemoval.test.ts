import { expect, it, vi } from 'vite-plus/test'
import type { OnlineAppearanceItem } from '@/core/appearance/appearance'

vi.mock('ant-design-vue', () => ({ message: { success: vi.fn(), warning: vi.fn() } }))
vi.mock('@/core/appearance/useTheme', () => ({
  useTheme: () => ({ loadAppearance: vi.fn() }),
}))
vi.mock('@/core/appearance/appearanceTryOn', () => ({
  useAppearanceTryOnStore: () => ({}),
}))
vi.mock('@/core/i18n', () => ({ translate: (key: string) => key }))
vi.mock('@/core/i18n/dateDisplay', () => ({ formatBackendDateTime: vi.fn() }))
vi.mock('@/core/telemetry/analytics', () => ({
  beginAnalyticsOperation: () => ({ finish: vi.fn() }),
}))
vi.mock('@/core/telemetry/preferenceAnalytics', () => ({ appearanceCategory: vi.fn() }))

it('clears only the removed category, file and installed version from market caches', async () => {
  vi.stubGlobal('window', {
    electronAPI: { getLogger: () => ({ debug: vi.fn(), warn: vi.fn() }) },
  })
  try {
    const { useOnlineAppearance } = await import('./useOnlineAppearance')
    const online = useOnlineAppearance({ categoryKey: 'all', install: vi.fn() })
    const theme: OnlineAppearanceItem = {
      fileKey: 'same',
      categoryKey: 'theme',
      displayName: 'Theme',
      description: '',
      ownerUsername: 'fixture',
      publishedVersionNo: 2,
      publishedAt: '',
      updatedAt: '',
      installed: { appearanceId: 'same-id', versionNo: 1 },
      hasCover: false,
    }
    const mascot = { ...theme, categoryKey: 'mascot' as const }
    const replacement = {
      ...theme,
      installed: { appearanceId: 'same-id', versionNo: 2 },
    }
    online.items.value = [theme, mascot, replacement]
    online.forgetInstalled(theme)
    expect(online.items.value).toEqual([{ ...theme, installed: null }, mascot, replacement])
  } finally {
    vi.unstubAllGlobals()
  }
})

it('updates only remaining installed resources while the post-removal scan is pending or fails', async () => {
  const theme: OnlineAppearanceItem = {
    fileKey: 'same',
    categoryKey: 'theme',
    displayName: 'Theme',
    description: '',
    ownerUsername: 'fixture',
    publishedVersionNo: 2,
    publishedAt: '',
    updatedAt: '',
    installed: { appearanceId: 'same-id', versionNo: 1 },
    hasCover: false,
  }
  const mascot = { ...theme, categoryKey: 'mascot' as const }
  const failure = { success: false, code: 'UNSUPPORTED' as const }
  let mode: 'initial' | 'pending' | 'failed' = 'initial'
  let finishScan!: (result: typeof failure) => void
  const pending = new Promise<typeof failure>(resolve => {
    finishScan = resolve
  })
  const prepare = vi.fn(async () => ({
    success: true,
    token: 'mascot-token',
    appearance: { id: 'same-id' },
  }))
  const install = vi.fn(async () => 'installed' as const)
  vi.stubGlobal('window', {
    electronAPI: {
      getLogger: () => ({ warn: vi.fn() }),
      listOnlineAppearances: vi.fn(async (_query, category) => {
        if (mode === 'initial') {
          return { success: true, items: [category === 'theme' ? theme : mascot] }
        }
        if (mode === 'pending' && category === 'theme') return pending
        return failure
      }),
      prepareOnlineAppearance: prepare,
    },
  })
  try {
    const { useOutdatedAppearances } = await import('./useOutdatedAppearances')
    const outdated = useOutdatedAppearances({ install })
    await outdated.refresh()
    expect(outdated.items.value).toEqual([theme, mascot])
    // The successful deletion is of v2; the failed scan still retained the older v1.
    outdated.forgetInstalled({ ...theme, installed: { appearanceId: 'same-id', versionNo: 2 } })

    mode = 'pending'
    const refreshing = outdated.refresh()
    mode = 'failed'
    try {
      expect(outdated.loading.value).toBe(true)
      expect(await outdated.updateAll()).toEqual({ succeeded: 1, failed: 0 })
      expect(prepare.mock.calls).toEqual([['same', 2, 'mascot']])
      expect(install.mock.calls).toEqual([
        [
          'mascot-token',
          'mascot',
          {
            preserveCurrentSelection: true,
            allowReplaceId: 'same-id',
          },
        ],
      ])
    } finally {
      finishScan(failure)
      await refreshing
    }
    expect(outdated.items.value).toEqual([mascot])
  } finally {
    vi.unstubAllGlobals()
  }
})
