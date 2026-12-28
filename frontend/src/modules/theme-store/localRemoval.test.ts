import { expect, it, vi } from 'vite-plus/test'
import type { OnlineAppearanceItem } from '@/core/appearance/appearance'

vi.mock('ant-design-vue', () => ({ message: {} }))
vi.mock('@/core/appearance/useTheme', () => ({
  useTheme: () => ({ loadAppearance: vi.fn() }),
}))
vi.mock('@/core/appearance/appearanceTryOn', () => ({
  useAppearanceTryOnStore: () => ({}),
}))
vi.mock('@/core/i18n', () => ({ translate: (key: string) => key }))
vi.mock('@/core/i18n/dateDisplay', () => ({ formatBackendDateTime: vi.fn() }))
vi.mock('@/core/telemetry/analytics', () => ({ beginAnalyticsOperation: vi.fn() }))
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
