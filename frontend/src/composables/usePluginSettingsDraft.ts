import { computed, reactive, ref, shallowRef } from 'vue'
import { ApiResponseError } from '@/utils/apiResult'

export type SettingsValues = Record<string, Record<string, unknown>>

export interface SettingsChange {
  group: string
  field: string
}

/** 配置值来自 JSON 接口，按 JSON 深拷贝与比较即可。 */
const clone = <T>(value: T): T =>
  value === undefined ? value : (JSON.parse(JSON.stringify(value)) as T)
// 库存和养成目标本身是 JSON 字符串。其它字段改变时无需再次序列化它们。
const sameValue = (left: unknown, right: unknown) =>
  Object.is(left, right) ||
  (left !== null && typeof left === 'object' && JSON.stringify(left) === JSON.stringify(right))

/** 与上次读取的值相比有改动的字段，按分组与字段顺序。 */
export function settingsChanges(
  values: SettingsValues,
  baseline: SettingsValues
): SettingsChange[] {
  const groups = new Set([...Object.keys(baseline), ...Object.keys(values)])
  return [...groups].flatMap(group => {
    const current = values[group] ?? {}
    const original = baseline[group] ?? {}
    const fields = new Set([...Object.keys(original), ...Object.keys(current)])
    return [...fields].flatMap(field =>
      sameValue(current[field], original[field]) ? [] : [{ group, field }]
    )
  })
}

/**
 * 插件设置页的编辑稿：记住上次读取的值，算出未保存的更改，支持放弃与重读时保留改动。
 * 重读（切换语言、按钮类字段执行后）默认保留编辑中的值，只有保存成功或换了插件才整体替换。
 */
export function usePluginSettingsDraft(blockInput?: () => boolean) {
  const values = reactive<SettingsValues>({})
  const errors = ref<Record<string, string>>({})
  const baseline = shallowRef<SettingsValues>({})
  // 后台读取期间同一字段被双方修改，保留新输入，等待用户核对。
  const review = reactive(new Set<string>())

  const changes = computed(() => settingsChanges(values, baseline.value))
  const dirtyCount = computed(() => changes.value.length)

  const assign = (next: SettingsValues) => {
    for (const key of Object.keys(values)) delete values[key]
    for (const [group, fields] of Object.entries(next)) values[group] = clone(fields)
  }

  /** 用读取结果替换编辑稿；keepDraft 时把仍存在的分组里的改动放回去。 */
  const reset = (
    next: SettingsValues,
    options: { keepDraft: boolean; atRead?: SettingsValues; onConflict?: (key: string) => void }
  ) => {
    if (!options.keepDraft) review.clear()
    const previous = baseline.value
    const previousErrors = errors.value
    errors.value = {}
    const kept = options.keepDraft
      ? changes.value.map(change => ({
          ...change,
          value: clone(values[change.group]?.[change.field]),
        }))
      : []
    baseline.value = clone(next)
    assign(next)
    for (const { group, field, value } of kept) {
      const fields = values[group]
      const key = `${group}.${field}`
      if (!fields || sameValue(value, fields[field])) {
        review.delete(key)
        continue
      }
      if (options.onConflict && !sameValue(previous[group]?.[field], fields[field])) {
        // 仅作废读取前的旧编辑，防止重新提交过期列表。尚未核对的新输入不能被回读覆盖。
        if (!review.has(key) && sameValue(options.atRead?.[group]?.[field], value)) {
          options.onConflict(key)
          continue
        }
        review.add(key)
      }
      if (previousErrors[key]) errors.value[key] = previousErrors[key]
      fields[field] = value
    }
  }

  const update = (group: string, field: string, value: unknown) => {
    if (blockInput?.()) return
    const key = `${group}.${field}`
    delete errors.value[key]
    if (review.has(key) && sameValue(value, baseline.value[group]?.[field])) review.delete(key)
    if (!values[group]) values[group] = {}
    values[group][field] = value
  }

  /** 放弃改动，恢复到上次读取的值。 */
  const discard = () => {
    review.clear()
    errors.value = {}
    assign(baseline.value)
  }

  const discardField = (group: string, field: string) =>
    update(group, field, clone(baseline.value[group]?.[field]))

  /** 局部提交不能清掉其他未保存字段的校验提示。 */
  function clearErrors(fields?: SettingsChange[]) {
    if (!fields) errors.value = {}
    else for (const { group, field } of fields) delete errors.value[`${group}.${field}`]
  }

  const saveFailed = (error: unknown, fields?: SettingsChange[]) => {
    clearErrors(fields)
    if (error instanceof ApiResponseError) Object.assign(errors.value, error.fieldErrors)
  }

  function patch(submitted: SettingsValues, fields = changes.value) {
    const data: SettingsValues = {}
    for (const { group, field } of fields) (data[group] ??= {})[field] = submitted[group]?.[field]
    return data
  }

  /** 提交时刻的编辑值快照，保存成功后交给 commit。 */
  const snapshot = (fields?: SettingsChange[]): SettingsValues =>
    clone(fields ? patch(values, fields) : { ...values })

  /**
   * 保存成功后把基线设为刚提交的值，编辑稿里此后的改动仍算未保存。
   * 之后的重读失败也不会让已保存的内容继续显示成未保存。
   */
  const commit = (submitted: SettingsValues, fields?: SettingsChange[]) => {
    clearErrors(fields)
    if (!fields) baseline.value = clone(submitted)
    else {
      const next = { ...baseline.value }
      for (const { group, field } of fields) {
        if (next[group] === baseline.value[group]) next[group] = { ...baseline.value[group] }
        next[group]![field] = clone(submitted[group]?.[field])
      }
      baseline.value = next
    }
  }

  return {
    values,
    errors,
    review,
    saveFailed,
    changes,
    dirtyCount,
    reset,
    update,
    discard,
    discardField,
    snapshot,
    patch,
    commit,
  }
}
