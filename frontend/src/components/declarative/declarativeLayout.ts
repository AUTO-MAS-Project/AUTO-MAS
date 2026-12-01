import type { ConfigEntry_ui, UiSection, UiStep } from '@/api'
import { computed, reactive, ref, watch, type ComputedRef } from 'vue'
import type { DeclarativeHint } from '@/composables/useDeclarativeOptions'
import type { DeclarativeTableHint } from './DeclarativeTable.vue'

export const declarativeGroups = (ui?: ConfigEntry_ui | null) =>
  Object.entries(ui?.hints ?? {}).flatMap(([name, hints]) =>
    Array.isArray(hints) && hints.length ? [{ name, hints }] : []
  )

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

export function isWideField(hint: DeclarativeHint) {
  return (
    hint.component === 'path' ||
    hint.component === 'textarea' ||
    hint.widget === 'textarea' ||
    hint.format === 'json-list' ||
    (hint.multiple && hint.ordered)
  )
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
type FieldLocation = { group: string; field: string }

/** Blocks can select a whole group or individual fields without moving stored values. */
export function selectDeclarativeGroups(groups: LayoutGroup[], selectors: string[]) {
  const selection = new Map<string, string[]>()
  for (const selector of selectors) {
    const [name, field] = selector.split('.', 2)
    if (!name) continue
    if (!selection.has(name)) selection.set(name, [])
    if (field) selection.get(name)!.push(field)
  }
  return [...selection].flatMap(([name, fields]) => {
    const group = groups.find(item => item.name === name)
    if (!group) return []
    if (selectors.includes(name)) return [group]
    const hints = [...new Set(fields)].flatMap(field =>
      group.hints.filter(hint => hint.field === field)
    )
    return hints.length ? [{ name, hints }] : []
  })
}
type CardContent =
  | { table: DeclarativeTableHint; columnTypes: Record<string, string> }
  | { group: LayoutGroup }

const isAction = (hint: DeclarativeHint | undefined) =>
  hint?.component === 'button' || hint?.component === 'dropdown-button'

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
