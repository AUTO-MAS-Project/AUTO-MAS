// 脚本类型定义
import type {
  MaaConfig,
  GeneralConfig,
  ScriptCreateIn,
  PluginProvidedScriptType,
  ScriptGetOut,
  ScriptIndexItem as ApiScriptIndexItem,
} from '@/api'

export type BuiltinScriptType = `${ScriptCreateIn['type']}`
export type ScriptType = PluginProvidedScriptType['scriptKey']

export const PLUGIN_EDITOR_SCRIPT_TYPES = [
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
] as const satisfies readonly BuiltinScriptType[]
export type PluginEditorScriptType = (typeof PLUGIN_EDITOR_SCRIPT_TYPES)[number]

// 草稿由显式默认值初始化；路径保留 null，其余可编辑字段要求有值。
type DraftGroup<T, Nullable extends keyof T = never> = {
  [K in keyof T]-?: K extends Nullable ? Exclude<T[K], undefined> : NonNullable<T[K]>
}

export interface MAAScriptConfig {
  Info: DraftGroup<NonNullable<MaaConfig['Info']>, 'Path'>
  Run: DraftGroup<NonNullable<MaaConfig['Run']>>
  Update: DraftGroup<
    Pick<
      NonNullable<MaaConfig['Update']>,
      'TakeoverEnabled' | 'MirrorChyanCDK' | 'Channel' | 'PackageMode'
    >
  >
}

export interface GeneralScriptConfig {
  Game: DraftGroup<NonNullable<GeneralConfig['Game']>, 'Path'>
  Info: DraftGroup<NonNullable<GeneralConfig['Info']>, 'RootPath'>
  Run: DraftGroup<NonNullable<GeneralConfig['Run']>>
  Script: DraftGroup<NonNullable<GeneralConfig['Script']>, 'ConfigPath' | 'LogPath' | 'ScriptPath'>
}

// API 读取用于展示，不充当已初始化草稿或更新 Payload。
export interface ScriptDetail extends Pick<ApiScriptIndexItem, 'uid' | 'activityGame'> {
  type: ScriptType
  scriptConfigType: string
  name: string
  config: ScriptGetOut['data'][string]
}
