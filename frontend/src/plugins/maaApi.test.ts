import axios from 'axios'
import { afterEach, expect, it, vi } from 'vite-plus/test'
import { OpenAPI } from '@/api'
import { MaaPrivateApi } from './maaApi'
import { AdapterSetupService } from '@/composables/useAdapterSetupApi'
import { useScriptApi } from '@/composables/useScriptApi'

const finish = vi.hoisted(() => vi.fn())
vi.mock('@/utils/analytics', () => ({
  beginAnalyticsOperation: () => ({ finish }),
}))
vi.mock('@/composables/useAudioPlayer', () => ({ useAudioPlayer: () => ({ playSound: vi.fn() }) }))

afterEach(() => {
  vi.restoreAllMocks()
  finish.mockClear()
})

it('uses the shared transport for private MAA requests without changing payloads or responses', async () => {
  const response = { code: 200, status: 'success', index: -1, targets: '[]' }
  const network = vi.spyOn(axios, 'request').mockResolvedValue({ status: 200, data: response })
  const calls = [
    {
      run: () =>
        AdapterSetupService.importInfrastructureApiScriptsUserInfrastructurePost({
          scriptId: 's',
          userId: 'u',
          jsonFile: 'plan.json',
        }),
      path: '/user/infrastructure',
      body: { scriptId: 's', userId: 'u', jsonFile: 'plan.json' },
    },
    {
      run: () =>
        AdapterSetupService.setInfrastPlanSelectApiScriptsUserInfrastructurePlanSelectPost({
          scriptId: 's',
          userId: 'u',
          index: -1,
        }),
      path: '/user/infrastructure/plan-select',
      body: { scriptId: 's', userId: 'u', index: -1 },
    },
    {
      run: () =>
        AdapterSetupService.parseMaaCultivateImportApiScriptsMaaCultivateImportPost({
          scriptId: 's',
          content: '{}',
        }),
      path: '/maa/cultivate/import',
      body: { scriptId: 's', content: '{}' },
    },
  ]
  for (const call of calls) {
    const pending = call.run()
    expect(pending.cancel).toBeTypeOf('function')
    expect(await pending).toBe(response)
    expect(network).toHaveBeenLastCalledWith(
      expect.objectContaining({
        method: 'POST',
        url: `${OpenAPI.BASE}/api/plugin/maa_adapter${call.path}`,
        data: call.body,
      })
    )
  }
  expect(finish).toHaveBeenCalledTimes(3)
  expect(finish).toHaveBeenCalledWith(
    expect.objectContaining({ operation_kind: 'import', outcome: 'success' })
  )
  expect(finish).toHaveBeenCalledWith(
    expect.objectContaining({ operation_kind: 'save', outcome: 'success' })
  )
  expect(finish).toHaveBeenCalledWith(
    expect.objectContaining({ operation_kind: 'preview', outcome: 'success' })
  )
})

it('keeps blank CDK fallback input and propagates transport failure', async () => {
  const data = { status: 'valid', expiredTime: null, usingGlobalCdk: true }
  const network = vi
    .spyOn(axios, 'request')
    .mockResolvedValueOnce({ status: 200, data: { code: 200, data } })
  expect((await MaaPrivateApi.queryMirrorCdk('')).data).toBe(data)
  expect(network).toHaveBeenCalledWith(
    expect.objectContaining({
      url: `${OpenAPI.BASE}/api/plugin/maa_adapter/mirror-cdk`,
      data: { type: 'MAA', cdk: '' },
    })
  )
  network.mockRejectedValueOnce(new Error('offline'))
  await expect(MaaPrivateApi.queryMirrorCdk('draft')).rejects.toThrow('offline')
})

it('preserves the script CDK query result and its failure fallback', async () => {
  const data = { status: 'valid', expiredTime: 123, usingGlobalCdk: false }
  const network = vi
    .spyOn(axios, 'request')
    .mockResolvedValueOnce({ status: 200, data: { code: 200, data } })
    .mockResolvedValueOnce({ status: 200, data: { code: 500, data } })
    .mockRejectedValueOnce(new Error('offline'))
  const api = useScriptApi()
  expect(await api.queryMirrorCdk('draft')).toEqual(data)
  expect(await api.queryMirrorCdk('draft')).toEqual({
    status: 'error',
    expiredTime: null,
    usingGlobalCdk: false,
  })
  expect(await api.queryMirrorCdk('  ')).toEqual({
    status: 'error',
    expiredTime: null,
    usingGlobalCdk: true,
  })
  expect(network).toHaveBeenCalledTimes(3)
})
