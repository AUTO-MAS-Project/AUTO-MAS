import type { DeclarativeHint, DeclarativeOption } from '@/plugin-panel/declarative/useDeclarativeOptions'
import type { ConfigModeOption } from './configModeOptions'

/** 布尔开关允许两态；Literal / 枚举及动态来源严格采用实际选项，空列表不补造选项。 */
export function overlayValues(hint?: DeclarativeHint, options: DeclarativeOption[] = []) {
  if (!hint) return []
  if (!hint.options && !hint.option_source && !hint.endpoint && hint.component === 'switch')
    return [true, false]
  return options.flatMap(option => (typeof option.value === 'boolean' ? [option.value] : []))
}

export function sourceCards(
  hint: DeclarativeHint | undefined,
  options: DeclarativeOption[],
  t: (key: string) => string,
  presets?: ConfigModeOption[]
): ConfigModeOption[] {
  if (!hint) return []
  const keys: Record<string, [string, string, ConfigModeOption['icon']]> = {
    shared: ['script', 'useScriptS', 'database'],
    independent: ['user', 'useThisUserS', 'database'],
    native: ['directControl', 'useScriptSCurrent', 'setting'],
  }
  return options.flatMap(option => {
    if (typeof option.value !== 'string' && typeof option.value !== 'boolean') return []
    const preset = presets?.find(item => item.value === option.value)
    if (presets && !preset) return []
    const key = keys[String(option.value)]
    return [
      {
        value: option.value,
        title:
          preset?.title ??
          (key ? t(`core.edit.${key[0]}`) : (option.label ?? String(option.value))),
        description: preset?.description ?? (key ? t(`core.edit.${key[1]}`) : ''),
        icon: preset?.icon ?? key?.[2],
        ...preset,
        disabled: hint.editable === false || preset?.disabled,
      },
    ]
  })
}
