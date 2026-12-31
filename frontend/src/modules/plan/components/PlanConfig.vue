<template>
  <SectionCard class="plan-config-card" :class="{ 'plan-config-compact': compact }">
    <template #title>
      <span v-if="!isEditingPlanName" class="plan-title-display">
        <span class="plan-title-text">{{ currentPlanName || t('core.plan.configTitle') }}</span>
        <a-button
          type="text"
          size="small"
          class="plan-edit-btn"
          @click="$emit('start-edit-plan-name')"
        >
          <template #icon>
            <EditOutlined />
          </template>
        </a-button>
      </span>
      <span v-else class="plan-title-input">
        <a-input
          :value="currentPlanName"
          :placeholder="t('core.plan.namePlaceholder')"
          :maxlength="50"
          @update:value="$emit('update:current-plan-name', $event)"
          @blur="$emit('finish-edit-plan-name')"
          @press-enter="$emit('finish-edit-plan-name')"
        />
      </span>
      <slot name="status" />
    </template>
    <template #actions>
      <a-space wrap class="plan-header-controls">
        <template v-if="supportsSchedule">
          <span class="mode-label">{{ t('core.plan.modeLabel') }}</span>
          <a-segmented
            :value="currentMode"
            :disabled="disabled"
            :options="[
              { label: t('core.plan.modeAll'), value: 'ALL' },
              { label: t('core.plan.modeWeekly'), value: 'Weekly' },
              { label: t('core.plan.modeRotate'), value: 'Rotate' },
            ]"
            @change="handleModeChange"
          />
          <!-- 只有多天轮换用得上这个天数，别的模式下摆出来会让人以为周计划也按它排 -->
          <template v-if="currentMode === 'Rotate'">
            <span class="mode-label">{{ t('core.plan.rotateDaysLabel') }}</span>
            <a-input-number
              :value="rotateDays"
              :disabled="disabled"
              :min="PLAN_ROTATE_DAYS_MIN"
              :max="PLAN_ROTATE_DAYS_MAX"
              size="small"
              class="rotate-days-input"
              @update:value="handleRotateDaysChange"
            />
          </template>
        </template>
        <!-- 只给提供了简化视图的类型显示这个切换，避免出现点了没反应的控件 -->
        <template v-if="supportsSimpleView">
          <span class="view-label">{{ t('core.plan.viewLabel') }}</span>
          <a-segmented
            :value="viewMode"
            :options="[
              { label: t('core.plan.viewConfig'), value: 'config' },
              { label: t('core.plan.viewSimple'), value: 'simple' },
            ]"
            @change="$emit('update:view-mode', $event)"
          />
        </template>
      </a-space>
    </template>

    <!-- 配置表格容器 -->
    <div class="config-table-container">
      <slot />
    </div>
  </SectionCard>
</template>

<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import { EditOutlined } from '@ant-design/icons-vue'
import { SectionCard } from '@/shared/ui'
import {
  PLAN_ROTATE_DAYS_MAX,
  PLAN_ROTATE_DAYS_MIN,
  clampRotateDays,
  type PlanMode,
} from '@/modules/plan/planDays'

const { t } = useI18n()

interface Props {
  currentPlanName: string
  currentMode: PlanMode
  /** 多天轮换的天数，只影响 Rotate 模式的列数 */
  rotateDays: number
  viewMode: 'config' | 'simple'
  supportsSchedule: boolean
  /** 该类型是否提供简化视图；为 false 时隐藏视图切换 */
  supportsSimpleView: boolean
  isEditingPlanName: boolean
  /** 摘要表使用紧凑标题，窄窗口允许执行模式换行。 */
  compact?: boolean
  /** 会改变计划表列的请求尚未完成时，暂停切模式和改天数。 */
  disabled?: boolean
}

interface Emits {
  (e: 'update:current-plan-name', value: string): void

  (e: 'update:current-mode', value: PlanMode): void

  (e: 'update:rotate-days', value: number): void

  (e: 'update:view-mode', value: 'config' | 'simple'): void

  (e: 'start-edit-plan-name'): void

  (e: 'finish-edit-plan-name'): void

  (e: 'mode-change'): void
}

defineProps<Props>()
const emit = defineEmits<Emits>()

const handleModeChange = (value: PlanMode) => {
  emit('update:current-mode', value)
  emit('mode-change')
}

const handleRotateDaysChange = (value: number | string | null) => {
  emit('update:rotate-days', clampRotateDays(value))
}
</script>

<style scoped>
.mode-label,
.view-label {
  color: var(--ant-color-text-secondary);
  font-size: 14px;
  font-weight: 500;
}

/* 轮换天数是三选一旁边的一个小数，给个固定宽度免得它随数字位数跳 */
.rotate-days-input {
  width: 72px;
}

.plan-config-card.ui-section-card {
  margin-bottom: 0;
}

.plan-config-card > :deep(.section-header) {
  position: sticky;
  top: 0;
  z-index: 3;
  background: var(--app-appearance-surface-bg, var(--ant-color-bg-container));
}

.plan-header-controls {
  justify-content: flex-end;
}

@container (max-width: 820px) {
  .plan-config-card > :deep(.section-header) {
    grid-template-columns: minmax(0, 1fr);
    row-gap: 10px;
  }

  .plan-config-card > :deep(.section-header .ui-section-card-actions) {
    grid-column: 1 / -1;
    grid-row: 2;
    justify-content: flex-start;
  }

  .plan-header-controls {
    justify-content: flex-start;
  }
}

.plan-title-display {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.plan-title-text {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.plan-edit-btn {
  flex-shrink: 0;
  color: var(--ant-color-primary);
  padding: 0;
}

.plan-title-input {
  flex: 1;
  min-width: 0;
  max-width: 400px;
}

.config-table-container {
  border-radius: 8px;
  /* 保留圆角裁剪，让错误提示跟随外层页面滚动。 */
  overflow: clip;
}

.plan-config-compact :deep(.section-header) {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.plan-title-input :deep(.ant-input) {
  border-radius: 8px;
  font-size: 16px;
  font-weight: 500;
  transition: all 0.2s ease;
}

.plan-title-input :deep(.ant-input:focus) {
  box-shadow: 0 0 0 2px var(--ant-color-primary);
}

@media (max-width: 768px) {
  .plan-title-input {
    max-width: 100%;
  }
}
</style>
