import { afterEach, expect, it, vi } from 'vite-plus/test'
import { UI_MASKED_VALUE } from '@/utils/fieldPatch'
import { updateDownloadApi } from './updateDownloadApi'

const readSettings = vi.hoisted(() => vi.fn())
vi.mock('@/api', () => ({ Service: { getScriptsApiSettingGetPost: readSettings } }))
afterEach(() => vi.unstubAllGlobals())

it.each([
  [UI_MASKED_VALUE, undefined],
  ['available-cdk', 'available-cdk'],
])('检查和下载更新只使用可读取的 CDK', async (stored, expected) => {
  readSettings.mockResolvedValue({
    code: 200,
    data: { Update: { Source: 'MirrorChyan', MirrorChyanCDK: stored } },
  })
  const appUpdateCheck = vi.fn()
  const appUpdateStart = vi.fn()
  vi.stubGlobal('window', { electronAPI: { appUpdateCheck, appUpdateStart } })
  await updateDownloadApi.check(true)
  await updateDownloadApi.start('v5.10.0', 'builtin')
  const check = appUpdateCheck.mock.calls[0][0]
  const download = appUpdateStart.mock.calls[0][1]
  for (const request of [check, download]) {
    expect(request.settings.Source).toBe('MirrorChyan')
    expect(request.settings.MirrorChyanCDK).toBe(expected)
  }
})
