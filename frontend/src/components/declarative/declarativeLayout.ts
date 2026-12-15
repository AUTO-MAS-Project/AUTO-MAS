import type { ConfigEntry_ui, UiSection, UiStep } from '@/api'
import { computed, reactive, ref, watch, type ComputedRef, type InjectionKey } from 'vue'
import type DeclarativeControl from './DeclarativeControl.vue'
import type { DeclarativeHint } from '@/composables/useDeclarativeOptions'
import type { DeclarativeTableHint } from './DeclarativeTable.vue'

export const declarativeGroups = (ui?: ConfigEntry_ui | null) =>
  Object.entries(ui?.hints ?? {}).flatMap(([name, hints]) =>
    Array.isArray(hints) && hints.length ? [{ name, hints }] : []
  )

/** 按编辑稿实时求 `show_when`，未命中的字段与整组一起隐藏；已受理的动作保持可见。 */
export function visibleGroups(
  groups: ReturnType<typeof declarativeGroups>,
  values: Record<string, Record<string, unknown>>
) {
  return groups.flatMap(({ name, hints }) => {
    const visible = hints.filter(hint => {
      if (hint.state === 'busy') return true
      const rule = hint.show_when
      if (!rule) return true
      return Object.entries(rule).every(([path, allowed]) => {
        const [group, field] = path.split('.')
        const current = values[group]?.[field]
        // 按原类型比较：数字 1 与文字 "1" 是不同选项
        return allowed.some(value => value === current)
      })
    })
    return visible.length ? [{ name, hints: visible }] : []
  })
}

/** 接口按组分列，表单按组分行，再由表格组件应用 transpose。 */
export const declarativeTables = (ui?: ConfigEntry_ui | null) =>
  (ui?.tables ?? []).map(table => ({ ...table, rows: table.columns, columns: table.rows }))

export function declarativeValues(
  groups: ReturnType<typeof declarativeGroups>,
  document: Record<string, unknown>
): Record<string, Record<string, unknown>> {
  return Object.fromEntries(
    groups.map(({ name, hints }) => {
      const source = document[name]
      const values = source && typeof source === 'object' ? Object.entries(source) : []
      const fields = values.filter(
        ([field]) => !hints.some(hint => hint.field === field && hint.state !== undefined)
      )
      return [name, Object.fromEntries(fields)]
    })
  )
}

const FIELD_SPANS: Record<string, number> = {
  button: 6,
  'dropdown-button': 6,
  switch: 6,
  select: 8,
  'ref-select': 8,
  number: 8,
  segmented: 8,
}

/** 24 格仅布局配置项，优先使用后端列宽声明，省略时使用控件宽度预设。 */
export function configurationFieldSpan(hint: DeclarativeHint): number {
  if (hint.span !== undefined) return hint.span
  if (
    hint.component === 'textarea' ||
    hint.widget === 'textarea' ||
    (hint.multiple && hint.ordered)
  )
    return 24
  return FIELD_SPANS[hint.widget === 'segmented' ? 'segmented' : (hint.component ?? 'input')] ?? 12
}

/** 按显示坐标取列。转置后同一列可能混合多种控件，此时留给表格自适应。 */
export function tableColumnTypes(
  table: DeclarativeTableHint,
  hintFor: (group: string, field: string) => DeclarativeHint | undefined
) {
  const types: Record<string, string> = Object.create(null)
  for (const column of table.transpose ? table.rows : table.columns) {
    const cells = table.transpose
      ? table.columns.map(field => hintFor(column, field))
      : table.rows.map(group => hintFor(group, column))
    const kinds = new Set(
      cells.filter(hint => hint !== undefined).map(hint => hint.component ?? 'input')
    )
    if (kinds.size === 1) types[column] = [...kinds][0]!
  }
  return types
}

type LayoutGroup = { name: string; hints: DeclarativeHint[] }

export const groupEnable = (group: LayoutGroup) =>
  group.hints.find(hint => hint.field === 'enabled')

export function groupFieldRows(group: LayoutGroup): DeclarativeHint[][] {
  const hints = group.hints.filter(hint => hint !== groupEnable(group))
  if (group.name !== 'notify') return [hints]
  const channels = ['if_send_mail', 'to_address', 'if_server_chan', 'server_chan_key']
  return [
    hints.filter(hint => !channels.includes(hint.field ?? '')),
    ...[
      ['if_send_mail', 'to_address'],
      ['if_server_chan', 'server_chan_key'],
    ].map(row => row.flatMap(field => hints.filter(hint => hint.field === field))),
  ].filter(row => row.length)
}

type FieldLocation = { group: string; field: string }
type CardContent =
  | { table: DeclarativeTableHint; columnTypes: Record<string, string> }
  | { group: LayoutGroup }

const isAction = (hint: DeclarativeHint | undefined) =>
  hint?.component === 'button' || hint?.component === 'dropdown-button'

export type PageActionPosition = '@header' | '@config_source'
type PageAction = {
  position: PageActionPosition
  key: string
  control: InstanceType<typeof DeclarativeControl>['$props']
  run: (value: unknown) => void
}

export const actionsDisabledKey: InjectionKey<ComputedRef<boolean>> =
  Symbol('configActionsDisabled')
export const pageActionsKey: InjectionKey<ComputedRef<PageAction[]>> = Symbol('configPageActions')

export const isPageAction = (
  hint: DeclarativeHint
): hint is DeclarativeHint & { action_ref: PageActionPosition } =>
  isAction(hint) && (hint.action_ref === '@header' || hint.action_ref === '@config_source')

export function resolveActionOwner(
  groups: LayoutGroup[],
  group: string,
  field: string
): FieldLocation | undefined {
  const action = groups.find(item => item.name === group)?.hints.find(hint => hint.field === field)
  if (!isAction(action)) return
  const ref = `${group}.${field}`
  for (const { name, hints } of groups) {
    const owner = hints.find(hint => hint.field && hint.action_ref === ref)
    if (owner?.field) return { group: name, field: owner.field }
  }
}

/** 先从可见字段中提取行内动作、表格，再按插件声明分步。 */
export function declarativeLayout(
  groups: LayoutGroup[],
  tables: DeclarativeTableHint[],
  steps: UiStep[] = [],
  sections: Record<string, UiSection> = {}
) {
  const fields = new Map<string, { group: string; hint: DeclarativeHint }>(
    groups.flatMap(({ name, hints }) =>
      hints.map(hint => [`${name}.${hint.field}`, { group: name, hint }] as const)
    )
  )
  const actions = new Map<string, { group: string; hint: DeclarativeHint }>()
  const referenced = new Set<string>()
  for (const [key, target] of fields) {
    if (!target.hint.field || !isAction(target.hint)) continue
    if (isPageAction(target.hint)) {
      referenced.add(key)
      continue
    }
    const owner = resolveActionOwner(groups, target.group, target.hint.field)
    if (!owner) continue
    actions.set(`${owner.group}.${owner.field}`, target)
    referenced.add(key)
  }
  const hintFor = (group: string, field: string) => {
    const key = `${group}.${field}`
    return referenced.has(key) ? undefined : fields.get(key)?.hint
  }
  const card = (key: string, fields: string[], content: CardContent) => ({
    key,
    fields,
    ...content,
    step: sections[key]?.step ?? steps[0]?.key ?? '',
    collapsible: !!sections[key]?.collapsible,
    defaultCollapsed: !!sections[key]?.default_collapsed,
  })
  const tableFields = new Set<string>()
  const cards = tables.flatMap((source, index) => {
    const rows = source.rows.filter(group => source.columns.some(field => hintFor(group, field)))
    const columns = source.columns.filter(field => rows.some(group => hintFor(group, field)))
    if (!rows.length) return []
    const table = { ...source, rows, columns }
    const keys = rows.flatMap(group =>
      columns.filter(field => hintFor(group, field)).map(field => `${group}.${field}`)
    )
    for (const key of keys) tableFields.add(key)
    return [
      card(table.key == null ? `anonymous-table:${index}` : `table:${table.key}`, keys, {
        table,
        columnTypes: tableColumnTypes(table, hintFor),
      }),
    ]
  })
  for (const { name, hints } of groups) {
    const remaining = hints.filter(
      ({ field }) => !referenced.has(`${name}.${field}`) && !tableFields.has(`${name}.${field}`)
    )
    if (remaining.length)
      cards.push(
        card(
          `group:${name}`,
          remaining.map(hint => `${name}.${hint.field}`),
          { group: { name, hints: remaining } }
        )
      )
  }
  const visibleSteps = (steps.length ? steps : [{ key: '' }])
    .map(step => ({
      ...step,
      cards: cards.filter(card => card.step === step.key),
    }))
    .filter(step => step.cards.length)
  return { steps: visibleSteps, cards, actions, hintFor }
}

/** 同一 UID 重读布局时保留折叠选择；后台字段错误优先于当前步骤。 */
export function useDeclarativeSteps(
  layout: ComputedRef<ReturnType<typeof declarativeLayout>>,
  uid: () => string,
  errors: () => Record<string, string>
) {
  const selected = ref('')
  const collapsedByUid = reactive(new Map<string, Record<string, boolean>>())
  watch(
    [uid, layout],
    ([id, { cards }], previous) => {
      if (id !== previous?.[0]) selected.value = ''
      if (!collapsedByUid.has(id)) collapsedByUid.set(id, {})
      const state = collapsedByUid.get(id)!
      for (const card of cards) state[card.key] ??= card.defaultCollapsed
    },
    { immediate: true, flush: 'sync' }
  )
  const collapsed = computed(() => collapsedByUid.get(uid())!)
  const current = computed({
    get: () =>
      Math.max(
        0,
        layout.value.steps.findIndex(step => step.key === selected.value)
      ),
    set: index => {
      selected.value = layout.value.steps[index].key
    },
  })
  watch(
    errors,
    fields => {
      for (const field of Object.keys(fields)) {
        const card = layout.value.cards.find(card => card.fields.includes(field))
        if (card) {
          selected.value = card.step
          collapsed.value[card.key] = false
          break
        }
      }
    },
    { immediate: true }
  )
  return { current, collapsed }
}
