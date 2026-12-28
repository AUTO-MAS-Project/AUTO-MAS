<script setup lang="ts">
import { nextTick, ref } from 'vue'
import type { RouteLocationNormalized } from 'vue-router'
import { createReusableTemplate, useElementSize } from '@vueuse/core'
import ConfigEditor from '@/modules/scripts/public/ConfigEditor'
import { type getPlanTypeDescriptor, type PlanChangeHandler } from '@/modules/plan/planTypeRegistry'
import type { PlanMode } from '@/modules/plan/planDays'
import type { PlanListItem } from '../planList'
import PlanConfig from './PlanConfig.vue'
import PlanSelector from './PlanSelector.vue'

const props = defineProps<{
  planList: PlanListItem[]
  plan: PlanListItem | null
  planId: string
  descriptor: ReturnType<typeof getPlanTypeDescriptor>
  hasPanel: boolean
  supportsSchedule: boolean
  tableData: Record<string, unknown>
  mode: PlanMode
  rotateDays: number
  pending: boolean
  rename: (planId: string, name: string) => Promise<boolean>
  changeField: PlanChangeHandler
}>()
const name = defineModel<string>('name', { required: true })
const viewMode = defineModel<'config' | 'simple'>('viewMode', { required: true })
const editingName = defineModel<boolean>('editingName', { required: true })
const emit = defineEmits<{
  select: [id: string]
  planMissing: [planId: string]
  reorder: [ids: string[]]
  mode: [mode: PlanMode]
  rotateDays: [days: number]
}>()

const [DefineTable, EditorTable] = createReusableTemplate()
const planTable = ref<{ beforeLeave?: () => boolean | Promise<boolean> } | null>(null)
const pluginEditor = ref<InstanceType<typeof ConfigEditor> | null>(null)
const saveTarget = ref<HTMLElement | null>(null)
// 窄窗口的模式选择会换到第二行，错误提示紧贴实际页头下沿。
const { height: headerHeight } = useElementSize(
  () => saveTarget.value?.closest<HTMLElement>('.section-header'),
  undefined,
  { box: 'border-box' }
)
defineExpose({
  beforeLeave: async (to?: RouteLocationNormalized) =>
    (await (planTable.value?.beforeLeave?.() ?? true)) &&
    (await (pluginEditor.value?.beforeLeave(to) ?? true)),
})

async function selectViewMode(next: 'config' | 'simple') {
  if (!props.hasPanel || (await (pluginEditor.value?.beforeLeave() ?? true))) viewMode.value = next
}

async function startEditName() {
  editingName.value = true
  await nextTick()
  const input = document.querySelector<HTMLInputElement>('.plan-title-input input')
  input?.focus()
  input?.select()
}

async function finishEditName() {
  if (!editingName.value || !props.plan) return
  editingName.value = false
  const plan = props.plan
  const next = name.value.trim()
  if (next === plan.name || !(await props.rename(plan.id, next))) {
    if (props.planId === plan.id) name.value = plan.name
  }
}
</script>

<template>
  <DefineTable>
    <component
      v-if="descriptor"
      :is="descriptor.tableComponent"
      ref="planTable"
      :table-data="tableData"
      :current-mode="mode"
      :view-mode="viewMode"
      :plan-id="planId"
      :handle-plan-change="changeField"
    />
  </DefineTable>
  <div class="plans-content">
    <PlanSelector
      :plan-list="planList"
      :active-plan-id="planId"
      @plan-change="emit('select', $event)"
      @reorder="emit('reorder', $event)"
      @rename="rename"
    />
    <PlanConfig
      v-model:current-plan-name="name"
      :style="{ '--plan-editor-header-height': headerHeight + 'px' }"
      :view-mode="viewMode"
      :current-mode="mode"
      :rotate-days="rotateDays"
      :supports-schedule="supportsSchedule"
      :supports-simple-view="descriptor?.supportsSimpleView ?? false"
      :is-editing-plan-name="editingName"
      :disabled="pending"
      @update:current-mode="emit('mode', $event)"
      @update:rotate-days="emit('rotateDays', $event)"
      @update:view-mode="selectViewMode"
      @start-edit-plan-name="startEditName"
      @finish-edit-plan-name="finishEditName"
    >
      <template #status><span ref="saveTarget" /></template>
      <ConfigEditor
        v-if="!descriptor || (hasPanel && viewMode === 'config')"
        ref="pluginEditor"
        mode="plan"
        :plan-id="planId"
        :save-target="saveTarget"
        @plan-missing="emit('planMissing', $event)"
      >
        <template v-if="descriptor" #fallback><EditorTable /></template>
      </ConfigEditor>
      <EditorTable v-else />
    </PlanConfig>
  </div>
</template>

<style scoped>
.plans-content {
  display: flex;
  flex-direction: column;
  gap: var(--app-page-content-gap);
}
</style>
