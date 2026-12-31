// 脚本类型定义
import type {
  PluginProvidedScriptType,
  ScriptGetOut,
  ScriptIndexItem as ApiScriptIndexItem,
} from '@/api'

export type ScriptType = PluginProvidedScriptType['scriptKey']

export const PLUGIN_EDITOR_SCRIPT_TYPES = [
  'General',
  'SRC',
  'MAA',
  'Whimbox',
  'BetterGI',
  'MaaFW',
  'M9A',
  'MSS',
  'OkNte',
  'MaaEnd',
  'ZzzOd',
  'BAAH',
  'Okww',
  'HSR',
] as const satisfies readonly ScriptType[]
export type PluginEditorScriptType = (typeof PLUGIN_EDITOR_SCRIPT_TYPES)[number]
export type BuiltinScriptType = PluginEditorScriptType

// API 读取用于展示，不充当已初始化草稿或更新 Payload。
export interface ScriptDetail extends Pick<ApiScriptIndexItem, 'uid' | 'activityGame'> {
  type: ScriptType
  scriptConfigType: string
  name: string
  config: ScriptGetOut['data'][string]
}
