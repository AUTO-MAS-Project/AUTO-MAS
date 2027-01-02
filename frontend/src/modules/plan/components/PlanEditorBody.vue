<script setup lang="ts">
import { nextTick, ref } from 'vue'
import type { RouteLocationNormalized } from 'vue-router'
import { useElementSize } from '@vueuse/core'
import ConfigEditor from '@/modules/scripts/public/ConfigEditor'
import type { PlanMode } from '@/modules/plan/planDays'
import type { PlanListItem } from '../planList'
import PlanConfig from './PlanConfig.vue'
import PlanSelector from './PlanSelector.vue'

const props = defineProps<{
  planList: PlanListItem[]
  plan: PlanListItem | null
  planId: string
  supportsSchedule: boolean
  mode: PlanMode
  rotateDays: number
  pending: boolean
  rename: (planId: string, name: string) => Promise<boolean>
}>()
const name = defineModel<string>('name', { required: true })
const editingName = defineModel<boolean>('editingName', { required: true })
const emit = defineEmits<{
  select: [id: string]
  planMissing: [planId: string]
  reorder: [ids: string[]]
  mode: [mode: PlanMode]
  rotateDays: [days: number]
}>()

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
    await (pluginEditor.value?.beforeLeave(to) ?? true),
})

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
      :current-mode="mode"
      :rotate-days="rotateDays"
      :supports-schedule="supportsSchedule"
      :is-editing-plan-name="editingName"
      :disabled="pending"
      @update:current-mode="emit('mode', $event)"
      @update:rotate-days="emit('rotateDays', $event)"
      @start-edit-plan-name="startEditName"
      @finish-edit-plan-name="finishEditName"
    >
      <template #status><span ref="saveTarget" /></template>
      <ConfigEditor
        ref="pluginEditor"
        mode="plan"
        :plan-id="planId"
        :save-target="saveTarget"
        @plan-missing="emit('planMissing', $event)"
      />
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
