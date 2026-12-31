import { createDeclarativeI18n } from '@/plugin-panel/declarative/declarativeI18n'
import { i18n, normalizeLocale, translate as t } from '@/core/i18n'
import { SCRIPT_METADATA } from '@/core/scripts/scriptMetadata'
import type { ScriptListItem, ScriptListUser } from '@/modules/scripts/scriptListModel'
import {
  isMaaFWFamily,
  maafwLabel,
  maafwLogo,
  maafwUsesProjectIcon,
  type MaaFWFamilyType,
} from '@/core/scripts/maafwFamily'
import { buildMaaFWScriptIconUrl } from '@/core/plugins/maafwProjectIcon'
export const getScriptLogo = () => SCRIPT_METADATA.General.logo

/** MaaFW 家族的头像：M9A、MSS 用适配条目上的图标；通用 MFW 用项目自己的图标，取不到由调用方回退 */
export const getMaaFWScriptLogo = (
  script: Pick<ScriptListItem, 'id' | 'iconSrc'> & { type: MaaFWFamilyType }
) =>
  maafwUsesProjectIcon(script.type)
    ? buildMaaFWScriptIconUrl(script.id)
    : (script.iconSrc ?? maafwLogo(script.type))

const CONFIG_SOURCE_KEYS: Record<string, string> = {
  shared: 'core.comp.configSourceShared',
  independent: 'core.comp.configSourceIndependent',
  native: 'core.comp.configSourceNative',
}

export function getUserConfigSummary(user: ScriptListUser) {
  const i = createDeclarativeI18n(
    i18n.global.t,
    (key, locale) => i18n.global.te(key, normalizeLocale(locale)),
    i18n.global.locale.value,
    user.namespace ?? '',
    'user'
  )
  const display = (field: 'server' | 'mode') => {
    const value = user.info[field]
    if (value == null || value === '') return ''
    const hint = user.hints?.find(item => item.field === field)
    const option = hint?.options?.find(option => option.value === value)
    if (hint?.options && !option) return ''
    if (field === 'mode' && CONFIG_SOURCE_KEYS[value]) return t(CONFIG_SOURCE_KEYS[value])
    return i.config('info.' + field + '.options.' + value) ?? option?.label ?? value
  }
  const overlay = user.info.if_quick_config === true ? t('core.comp.configOverlay') : ''
  return [display('server'), display('mode'), overlay].filter(Boolean).join(' · ')
}

export const getScriptTypeLabel = (script: ScriptListItem) => {
  if (script.typeLabel) return script.typeLabel
  const type = script.type
  // MFW 家族显示项目实际的名字（引导页读到 interface 时记进 info.ProjectLabel），没记过才显示
  // 类型标签（MFW / M9A …，不是内部类型名 MaaFW）
  if (isMaaFWFamily(type)) {
    return script.projectLabel?.trim() || maafwLabel(type)
  }
  return type
}
