import { useScriptApi } from '@/platform/scripts/useScriptApi'
import { fetchPluginScriptTypes } from '@/platform/plugins/usePluginScriptTypes'
import { buildOrbitModules, orbitKeysByScriptId, type OrbitModule } from '../satellite-config'
import { useSatelliteStatus } from '../useSatelliteStatus'

export function useSatelliteData(
  t: (key: string) => string,
  logger: Pick<ReturnType<typeof window.electronAPI.getLogger>, 'warn' | 'info'>
) {
  const { getScripts } = useScriptApi()
  const { statuses, refresh, setScriptKeys } = useSatelliteStatus()

  /** 插件声明决定显示哪些游戏，托管实例用于汇总游戏运行状态。 */
  async function loadVisibleModules(canApply?: () => boolean): Promise<OrbitModule[]> {
    let userScripts: Awaited<ReturnType<typeof getScripts>> = []
    let declarations: Awaited<ReturnType<typeof fetchPluginScriptTypes>> | undefined
    try {
      ;[userScripts, declarations] = await Promise.all([getScripts(), fetchPluginScriptTypes()])
    } catch (err) {
      logger.warn(`获取脚本列表失败，按空集合处理: ${String(err)}`)
    }

    if (canApply && !canApply()) return []
    const modules = buildOrbitModules(userScripts, declarations?.byScriptKey.values() ?? [], t)
    setScriptKeys(orbitKeysByScriptId(modules))
    if (modules.length === 0) {
      logger.info('没有可显示的卫星模块，仅渲染中心图标和轨道')
    }
    return modules
  }

  return { statuses, refresh, loadVisibleModules }
}
