import type { PluginRegistryDocument } from '@/api'

/** SignFlow 插件的注册名，注册记录另有宿主分配的 UID。 */
export const SIGNFLOW_PLUGIN_NAME = 'signflow'

export type SignFlowEntryTarget = {
  installed: boolean
  /** 已安装时指向该记录自己的设置页，未安装时进入插件市场。 */
  path: string
}

/** 把 Token 页入口解析成注册记录 UID，避免把插件名当作插件设置路由的记录 ID。 */
export function resolveSignFlowSettingsTarget(
  records: Record<string, PluginRegistryDocument> | null | undefined
): SignFlowEntryTarget {
  const installed = Object.values(records ?? {}).find(
    record => record.info?.plugin_name === SIGNFLOW_PLUGIN_NAME && Boolean(record.uid)
  )
  return installed
    ? { installed: true, path: `/plugins/${encodeURIComponent(installed.uid)}/settings` }
    : { installed: false, path: '/plugins/market' }
}
