// 即将移除：账号字段还没迁到小写 info / notify 的专项（MFW、M9A、MSS 等）仍把资料和通知存在
// 大写 Info / Notify。宿主区块只认小写，这里按账号声明换算读写位置，专项迁完即可整份删除。
// 判据与后端同一口径：app/task/user_expander.py 的 can_run_task_user、
// app/core/notify/bootstrap.py 的 TargetConfigView。
import { computed, type ComputedRef } from 'vue'
import { useI18n } from 'vue-i18n'
import type { ComponentHint } from '@/api'
import type { PluginPanelContext } from '@/host/usePluginUiRuntime'

type AccountGroup = 'info' | 'notify'
type LegacyFlags = Record<AccountGroup, boolean>
type LegacyField = {
  from: string
  /** 后端字段说明是写给开发者的，换成宿主词条；没有词条就不显示问号。 */
  tip?: string
  hint?: Partial<ComponentHint>
}

const LEGACY: Record<
  AccountGroup,
  { group: string; markers: string[]; fields: Record<string, LegacyField> }
> = {
  info: {
    group: 'Info',
    markers: ['Name', 'Status'],
    fields: {
      name: { from: 'Name' },
      enabled: { from: 'Status' },
      remained_day: { from: 'RemainedDay', tip: 'core.edit.daysLeftAccount1' },
      notes: { from: 'Notes', hint: { component: 'textarea' } },
      // 账号加密存储，但界面一直明文显示。
      id: { from: 'Id', hint: { secret: false } },
      password: { from: 'Password' },
      if_script_before_task: {
        from: 'IfScriptBeforeTask',
        tip: 'core.comp.runCustomScriptBefore',
      },
      script_before_task: { from: 'ScriptBeforeTask' },
      if_script_after_task: { from: 'IfScriptAfterTask', tip: 'core.comp.runCustomScriptAfter' },
      script_after_task: { from: 'ScriptAfterTask' },
    },
  },
  notify: {
    group: 'Notify',
    markers: ['Enabled'],
    fields: {
      enabled: { from: 'Enabled' },
      if_send_statistic: { from: 'IfSendStatistic' },
      if_send_mail: { from: 'IfSendMail', hint: { span: 6 } },
      to_address: { from: 'ToAddress', hint: { span: 18 } },
      if_server_chan: { from: 'IfServerChan', hint: { span: 6 } },
      server_chan_key: { from: 'ServerChanKey', hint: { span: 18, secret: true } },
    },
  },
}
const accountGroups = Object.keys(LEGACY) as AccountGroup[]
const isAccountGroup = (group: string): group is AccountGroup =>
  group === 'info' || group === 'notify'

/** 只看字段是否声明，不看能否编辑：账号锁定时全部只读，判据不能跟着变。 */
export function legacyAccountGroups(
  groups: readonly { name: string; hints: readonly ComponentHint[] }[]
): LegacyFlags {
  const uses = (name: AccountGroup) => {
    const { group, markers } = LEGACY[name]
    const hints = groups.find(item => item.name === group)?.hints
    return !!hints && markers.every(field => hints.some(hint => hint.field === field))
  }
  return { info: uses('info'), notify: uses('notify') }
}

/** 插件传来的字段名可能已是大写（如 'Id'），统一成宿主区块使用的小写名。 */
export function accountFieldName(legacy: LegacyFlags, group: AccountGroup, field: string) {
  if (!legacy[group]) return field
  const entry = Object.entries(LEGACY[group].fields).find(([, { from }]) => from === field)
  return entry?.[0] ?? field
}

/** 宿主区块的字段对应的实际读写位置；没有命中兼容时原样返回。 */
export function accountSource(legacy: LegacyFlags, group: string, field: string) {
  if (!isAccountGroup(group) || !legacy[group]) return { group, field }
  const source = LEGACY[group].fields[accountFieldName(legacy, group, field)]
  return source ? { group: LEGACY[group].group, field: source.from } : { group, field }
}

/** 给账号区块使用的面板：字段已迁小写时就是传入的面板本身。 */
export function useAccountPanel(getPanel: () => PluginPanelContext) {
  const { t } = useI18n()
  // 分别取布尔值，编辑引起的分组重算不会让区块换一份面板。
  const declared = (name: AccountGroup) =>
    computed(
      () => getPanel().surface === 'user' && legacyAccountGroups(getPanel().groups.value)[name]
    )
  const info = declared('info')
  const notify = declared('notify')
  const legacy = computed<LegacyFlags>(() => ({ info: info.value, notify: notify.value }))

  function projectHints(name: AccountGroup, current: ComponentHint[]): ComponentHint[] {
    const panel = getPanel()
    const { group, fields } = LEGACY[name]
    const source = panel.groups.value.find(item => item.name === group)?.hints ?? []
    const channelsOff = name === 'notify' && panel.values.value.Notify?.Enabled !== true
    const mapped = Object.entries(fields).flatMap(([field, { from, tip, hint }]) => {
      const declaredHint = source.find(item => item.field === from)
      if (!declaredHint) return []
      return [
        {
          ...declaredHint,
          ...hint,
          field,
          description: tip ? t(tip) : undefined,
          // 通知总开关关闭时，其余通知项不可修改。
          ...(channelsOff && field !== 'enabled' && { editable: false }),
        },
      ]
    })
    return [...mapped, ...current.filter(hint => !fields[hint.field ?? ''])]
  }

  const groups = computed(() => {
    const result = [...getPanel().groups.value]
    for (const name of accountGroups) {
      if (!legacy.value[name]) continue
      const index = result.findIndex(group => group.name === name)
      const hints = projectHints(name, result[index]?.hints ?? [])
      if (index < 0) result.push({ name, hints })
      else result[index] = { name, hints }
    }
    return result
  })

  // 两组分开计算，修改通知不会重置基本信息里尚未提交的输入。
  const projectedValues = (name: AccountGroup) =>
    computed(() => {
      const values = getPanel().values.value
      const { group, fields } = LEGACY[name]
      const source = values[group] ?? {}
      return {
        ...values[name],
        ...Object.fromEntries(
          Object.entries(fields).flatMap(([field, { from }]) =>
            from in source ? [[field, source[from]] as const] : []
          )
        ),
      }
    })
  const infoValues = projectedValues('info')
  const notifyValues = projectedValues('notify')
  const values = computed(() => ({
    ...getPanel().values.value,
    ...(info.value && { info: infoValues.value }),
    ...(notify.value && { notify: notifyValues.value }),
  }))

  function projectErrors(errors: Record<string, string>) {
    const result = { ...errors }
    for (const name of accountGroups) {
      if (!legacy.value[name]) continue
      const { group, fields } = LEGACY[name]
      for (const [field, { from }] of Object.entries(fields)) {
        const error = errors[`${group}.${from}`]
        if (error) result[`${name}.${field}`] = error
      }
    }
    return result
  }
  const fieldErrors = computed(() => projectErrors(getPanel().fieldErrors.value))

  const account: ComputedRef<PluginPanelContext> = computed(() => {
    const panel = getPanel()
    if (!info.value && !notify.value) return panel
    return {
      ...panel,
      groups,
      values,
      fieldErrors,
      async saveConfig(changes, phase) {
        const result = await panel.saveConfig(
          changes.map(({ group, field, value }) => ({
            ...accountSource(legacy.value, group, field),
            value,
          })),
          phase
        )
        return result.ok || !result.fieldErrors
          ? result
          : { ...result, fieldErrors: projectErrors(result.fieldErrors) }
      },
    }
  })
  return { account, legacy }
}
