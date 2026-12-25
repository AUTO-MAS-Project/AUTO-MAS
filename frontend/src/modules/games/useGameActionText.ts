import { useI18n } from 'vue-i18n'
import { createDeclarativeI18n } from '@/plugin-host/declarative/declarativeI18n'
import type { GameRow } from '@/platform/games/games'

/** 动作沿用配置字段的词条，按钮、弹窗共用同一名称。 */
export function useGameActionText(scope: 'game' | 'device', game: () => GameRow) {
  const { t, te, locale } = useI18n()
  return (field: string, fallback: string | undefined, part: string = 'label') => {
    const namespace = `plugins.${game().type.pluginName}.config`
    const text = createDeclarativeI18n(t, te, locale.value, namespace, scope)
    return text.config(`action.${field}.${part}`) ?? (fallback ? t(fallback) : '')
  }
}
