<template>
  <SectionCard class="plan-selector-card">
    <template #title>
      <span>{{ t('core.plan.selectLabel') }}</span>
      <a-tag :color="planList.length > 0 ? 'success' : 'default'">
        {{ t('core.plan.count', { count: planList.length }, planList.length) }}
      </a-tag>
    </template>

    <div class="plan-selection-container">
      <!-- 计划按钮组：拖手柄换位置，点按钮切计划，点铅笔改名 -->
      <draggable
        :model-value="planList"
        item-key="id"
        :animation="180"
        handle=".plan-drag-handle"
        ghost-class="plan-ghost"
        chosen-class="plan-chosen"
        class="plan-buttons-container"
        @update:model-value="onReorder"
      >
        <template #item="{ element: plan }">
          <div class="plan-button" :class="{ 'plan-button-active': plan.id === activePlanId }">
            <DragHandle class="plan-drag-handle" :title="t('core.plan.drag')" />

            <a-input
              v-if="editingPlanId === plan.id"
              v-model:value="editingName"
              class="plan-rename-input"
              size="small"
              :maxlength="50"
              :placeholder="t('core.plan.namePlaceholder')"
              @press-enter="finishRename"
              @blur="finishRename"
              @keydown.esc="cancelRename"
            />
            <a-button
              v-else
              type="text"
              class="plan-name"
              :aria-pressed="plan.id === activePlanId"
              @click="handlePlanClick(plan.id)"
            >
              {{ plan.name }}
              <a-tag v-if="hasMixedPlanTypes" color="blue" class="plan-type-tag">{{
                plan.typeLabel
              }}</a-tag>
            </a-button>

            <a-tag
              v-if="hasMixedPlanTypes && editingPlanId === plan.id"
              color="blue"
              class="plan-type-tag"
            >
              {{ plan.typeLabel }}
            </a-tag>

            <a-button
              v-if="editingPlanId !== plan.id"
              type="text"
              size="small"
              :aria-label="t('core.plan.rename')"
              :title="t('core.plan.rename')"
              @click="startRename(plan)"
            >
              <template #icon>
                <EditOutlined />
              </template>
            </a-button>
          </div>
        </template>
      </draggable>
    </div>
  </SectionCard>
</template>

<script setup lang="ts">
import DragHandle from '@/core/ui/DragHandle.vue'
import { computed, nextTick, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { EditOutlined } from '@ant-design/icons-vue'
import draggable from 'vuedraggable'
import { SectionCard } from '@/shared/ui'
import type { PlanListItem } from '../planList'

const { t } = useI18n()

interface Props {
  planList: PlanListItem[]
  activePlanId: string
}

const props = defineProps<Props>()
const emit = defineEmits<{
  'plan-change': [planId: string]
  reorder: [planIds: string[]]
  rename: [planId: string, name: string]
}>()

/** 正在改名的计划 id，空串表示没有计划处于改名态 */
const editingPlanId = ref('')
const editingName = ref('')

const handlePlanClick = (planId: string) => {
  if (planId === props.activePlanId) return
  emit('plan-change', planId)
}

const onReorder = (plans: PlanListItem[]) => {
  emit(
    'reorder',
    plans.map(plan => plan.id)
  )
}

const startRename = async (plan: PlanListItem) => {
  editingPlanId.value = plan.id
  editingName.value = plan.name
  await nextTick()
  // a-input 无前后缀时 class 落在 input 本体上，有包装时落在容器上
  const input =
    document.querySelector<HTMLInputElement>('input.plan-rename-input') ??
    document.querySelector<HTMLInputElement>('.plan-rename-input input')
  input?.focus()
  input?.select()
}

const finishRename = () => {
  const planId = editingPlanId.value
  if (!planId) return

  const plan = props.planList.find(item => item.id === planId)
  const nextName = editingName.value.trim()
  editingPlanId.value = ''

  // 空名或原名不改：交回原样，由父组件负责校验与提示
  if (!plan || (nextName === plan.name && nextName !== '')) return
  emit('rename', planId, nextName)
}

const cancelRename = () => {
  editingPlanId.value = ''
}

const hasMixedPlanTypes = computed(() => new Set(props.planList.map(plan => plan.type)).size > 1)
</script>

<style scoped>
.plan-selector-card.ui-section-card {
  margin-bottom: 0;
}

.plan-buttons-container {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
}

.plan-button {
  min-width: 140px;
  max-width: 100%;
  min-height: 40px;
  padding: 0 8px 0 4px;
  display: flex;
  align-items: center;
  gap: 8px;
  color: var(--ant-color-text);
  background: var(--ant-color-bg-container);
  border: 1px solid var(--ant-color-border);
  border-radius: 8px;
}

.plan-button-active {
  color: var(--ant-color-primary);
  background: var(--ant-color-primary-bg);
  border-color: var(--ant-color-primary);
  font-weight: 600;
}

.plan-name {
  text-align: left;
  color: inherit;
  font-weight: inherit;
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.plan-rename-input {
  flex: 1;
  min-width: 120px;
}

.plan-type-tag {
  margin: 0;
}

.plan-ghost {
  opacity: 0.35;
}
</style>
