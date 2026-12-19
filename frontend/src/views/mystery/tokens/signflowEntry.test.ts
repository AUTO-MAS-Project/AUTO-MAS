import { expect, it } from 'vite-plus/test'
import type { PluginRegistryDocument } from '@/api'
import { resolveSignFlowSettingsTarget } from './signflowEntry'

const registry = (
  entries: Record<string, { uid: string; plugin_name?: string | null; package_name?: string | null }>
) =>
  Object.fromEntries(
    Object.entries(entries).map(([key, entry]) => [
      key,
      {
        uid: entry.uid,
        info: { plugin_name: entry.plugin_name, package_name: entry.package_name },
      },
    ])
  ) as unknown as Record<string, PluginRegistryDocument>

it('按插件名找到 SignFlow 的安装记录并用记录 UID 打开设置页', () => {
  const target = resolveSignFlowSettingsTarget(
    registry({
      gacha: { uid: 'gacha-uid', plugin_name: 'signflow_gacha', package_name: 'signflow-gacha' },
      signflow: { uid: 'signflow-record-uid', plugin_name: 'signflow', package_name: 'signflow' },
    })
  )
  expect(target).toEqual({
    installed: true,
    path: '/plugins/signflow-record-uid/settings',
  })
})

it('SignFlow 未安装时回到插件市场', () => {
  expect(resolveSignFlowSettingsTarget(registry({ other: { uid: 'other-uid', plugin_name: 'other' } }))).toEqual({
    installed: false,
    path: '/plugins/market',
  })
  expect(resolveSignFlowSettingsTarget({})).toEqual({ installed: false, path: '/plugins/market' })
  expect(resolveSignFlowSettingsTarget(undefined)).toEqual({
    installed: false,
    path: '/plugins/market',
  })
})

it('只有包名 match 不算安装记录', () => {
  expect(
    resolveSignFlowSettingsTarget(
      registry({ other: { uid: 'other-uid', plugin_name: 'signflow-clone', package_name: 'signflow' } })
    )
  ).toEqual({ installed: false, path: '/plugins/market' })
})
