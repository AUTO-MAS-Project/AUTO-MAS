// @vitest-environment vue-client
import { afterEach, expect, it, vi } from 'vite-plus/test'

vi.mock('@/shared/composables/useAudioPlayer', () => ({ useAudioPlayer: vi.fn() }))

afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

it('关闭通用账号时保存 Info.Status 并记录停用成功', async () => {
  const trackEvent = vi.fn()
  vi.stubGlobal('window', {
    appEnvironment: 'production',
    electronAPI: {
      getLogger: () => ({ debug: vi.fn() }),
      analytics: { getContext: async () => 1, trackEvent },
    },
  })
  const { Service } = await import('@/api')
  const { useUserApi } = await import('./useUserApi')
  const save = vi
    .spyOn(Service, 'updateUserApiScriptsUserUpdatePost')
    .mockResolvedValue({ code: 200 })
  const data = { Info: { Status: false } }
  expect(await useUserApi().updateUser('s', 'u', data)).toBe(true)
  expect(save).toHaveBeenCalledWith({ scriptId: 's', userId: 'u', data })
  expect(trackEvent).toHaveBeenCalledWith(1, {
    name: 'user_manage_finished',
    props: expect.objectContaining({ action: 'disable', outcome: 'success' }),
  })
})
