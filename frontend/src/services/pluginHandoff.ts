import { shallowRef } from 'vue'

/** 应用生命周期维护当前插件交接号，供断线恢复和配置同步识别计划内停机。 */
export const pluginBatchHandoff = shallowRef<string>()
