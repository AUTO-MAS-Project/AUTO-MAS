import { computed, ref } from 'vue'
import type { ComponentHint } from '@/api'
import { visibleGroups } from '@/plugin-panel/declarative/declarativeLayout'

type Fields = Record<string, unknown>

interface FormSource {
  uid: string
  pluginName?: string
  hints?: ComponentHint[]
  actions?: ComponentHint[]
  values?: Record<string, Fields>
  data?: Fields | null
  disabled: boolean
}

/** 游戏和设备的单组动态表单。实时快照只更新底稿，不覆盖尚未保存的改动。 */
export function useGameConfigForm(
  scope: 'game' | 'device',
  group: string,
  source: () => FormSource
) {
  const model = computed(source)
  const edits = ref<Fields>({})
  const optionsInvalid = ref(false)
  const hints = computed(() =>
    (model.value.hints ?? [])
      .filter(hint => hint.field && hint.state === undefined && hint.component !== 'button')
      .map(hint =>
        hint.multiple && hint.component === 'input' ? { ...hint, component: 'textarea' } : hint
      )
  )
  const original = computed(() => {
    const fields: Fields = { ...model.value.data }
    for (const { field, multiple, component } of hints.value) {
      if (field && multiple && component === 'textarea' && Array.isArray(fields[field])) {
        fields[field] = fields[field].join('\n')
      }
    }
    return fields
  })
  const draft = computed(() => ({ ...original.value, ...edits.value }))
  const values = computed(() => ({
    ...model.value.values,
    [group]: draft.value,
  }))
  const groups = computed(() => {
    const fields = visibleGroups([{ name: group, hints: hints.value }], values.value)
    const actions = model.value.actions?.filter(action =>
      fields[0]?.hints.some(hint => hint.action_ref === 'action.' + action.field)
    )
    if (actions?.length) fields.push({ name: 'action', hints: actions })
    return fields
  })
  const form = computed(() => ({
    blockMode: true,
    hideGroupTitle: true,
    uid: model.value.uid,
    pluginName: model.value.pluginName,
    namespace: `plugins.${model.value.pluginName}.config`,
    scope,
    groups: groups.value,
    values: values.value,
    disabled: model.value.disabled,
  }))

  function changeField(_group: string, field: string, value: unknown) {
    if (JSON.stringify(value) === JSON.stringify(original.value[field])) delete edits.value[field]
    else edits.value[field] = value
  }

  function resetDraft() {
    edits.value = {}
    optionsInvalid.value = false
  }

  function collectFields(create = false) {
    const fields: Fields = {}
    for (const hint of groups.value[0]?.hints ?? []) {
      const field = hint.field
      if (
        !field ||
        !hint.editable ||
        (!create && !Object.prototype.hasOwnProperty.call(edits.value, field))
      )
        continue
      const value = draft.value[field]
      if (hint.multiple && hint.component === 'textarea' && typeof value === 'string') {
        fields[field] = value.split(/\r?\n/).filter(Boolean)
      } else {
        fields[field] =
          (field === 'name' || field === 'adb_address') && typeof value === 'string'
            ? value.trim()
            : value
      }
    }
    return fields
  }

  const dirty = computed(() => Object.keys(edits.value).length > 0)
  return { form, dirty, optionsInvalid, changeField, resetDraft, collectFields }
}
