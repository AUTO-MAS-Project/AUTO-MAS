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
    <template v-if="supportsSimpleView" #actions>
      <a-space :wrap="compact">
        <span class="view-label">{{ t('core.plan.viewLabel') }}</span>
        <a-segmented
          :value="viewMode"
          :options="[
            { label: t('core.plan.viewConfig'), value: 'config' },
            { label: t('core.plan.viewSimple'), value: 'simple' },
          ]"
          @change="$emit('update:view-mode', $event)"
        />
      </a-space>
    </template>

    <div class="plan-config-body">
      <div v-if="supportsSchedule" class="plan-mode-bar">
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
      </div>

      <!-- 固定高度日程带：三模式原位切换，避免内容区上下跳动 -->
      <div v-if="supportsSchedule" class="plan-schedule-band">
        <Transition name="plan-band" mode="out-in">
          <div v-if="currentMode === 'Rotate'" key="rotate" class="plan-band-inner">
            <div class="rotate-stepper-group">
              <span class="rotate-text">{{ t('core.plan.rotateEvery') }}</span>
              <div class="rotate-stepper">
                <a-button
                  type="text"
                  size="small"
                  class="rotate-step-btn"
                  :aria-label="t('core.plan.rotateDecrease')"
                  :disabled="disabled || rotateDays <= PLAN_ROTATE_DAYS_MIN"
                  @click="stepRotateDays(-1)"
                >
                  −
                </a-button>
                <span class="rotate-step-value">{{ rotateDays }}</span>
                <a-button
                  type="text"
                  size="small"
                  class="rotate-step-btn"
                  :aria-label="t('core.plan.rotateIncrease')"
                  :disabled="disabled || rotateDays >= PLAN_ROTATE_DAYS_UI_MAX"
                  @click="stepRotateDays(1)"
                >
                  +
                </a-button>
              </div>
              <span class="rotate-text">{{ t('core.plan.rotateCycleUnit') }}</span>
            </div>

            <div class="rotate-day-pills">
              <span v-for="day in rotateDays" :key="day" class="rotate-day-pill">
                {{ t('core.plan.rotateDay', { n: day }) }}
              </span>
            </div>

            <span class="rotate-range">{{
              t('core.plan.rotateRange', {
                min: PLAN_ROTATE_DAYS_MIN,
                max: PLAN_ROTATE_DAYS_UI_MAX,
              })
            }}</span>
          </div>

          <div v-else :key="currentMode" class="plan-band-inner">
            <span class="band-dot" />
            <span class="mode-desc">{{ modeDescription }}</span>
          </div>
        </Transition>
      </div>

      <!-- 配置表格容器 -->
      <div class="config-table-container">
        <slot />
      </div>
    </div>
  </SectionCard>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { EditOutlined } from '@ant-design/icons-vue'
import { SectionCard } from '@/components/ui'
import { PLAN_ROTATE_DAYS_MIN, PLAN_ROTATE_DAYS_UI_MAX, type PlanMode } from '@/utils/planDays'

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

const props = defineProps<Props>()
const emit = defineEmits<Emits>()

const modeDescription = computed(() => {
  if (props.currentMode === 'Weekly') return t('core.plan.modeWeeklyDesc')
  if (props.currentMode === 'Rotate') return t('core.plan.modeRotateDesc')
  return t('core.plan.modeAllDesc')
})

const handleModeChange = (value: PlanMode) => {
  emit('update:current-mode', value)
  emit('mode-change')
}

const stepRotateDays = (delta: number) => {
  const base = props.rotateDays
  const next =
    delta < 0 && base > PLAN_ROTATE_DAYS_UI_MAX
      ? PLAN_ROTATE_DAYS_UI_MAX
      : Math.min(Math.max(base + delta, PLAN_ROTATE_DAYS_MIN), PLAN_ROTATE_DAYS_UI_MAX)
  if (next !== base) emit('update:rotate-days', next)
}
</script>

<style scoped>
.view-label {
  color: var(--ant-color-text-secondary);
  font-size: 14px;
  font-weight: 500;
}

.plan-config-card.ui-section-card {
  margin-bottom: 0;
}

.plan-config-card > :deep(.section-header) {
  position: sticky;
  top: 0;
  z-index: 3;
  background: var(--ant-color-bg-container);
}

.plan-config-body {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.plan-mode-bar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 12px;
}

.plan-schedule-band {
  min-height: 46px;
  display: flex;
  align-items: center;
  padding: 8px 14px;
  border-radius: 10px;
  background: var(--ant-color-fill-quaternary);
  border: 1px solid var(--ant-color-border-secondary);
  overflow: hidden;
}

.plan-band-inner {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px 12px;
  width: 100%;
  min-height: 28px;
}

.band-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--ant-color-primary);
  opacity: 0.75;
  flex-shrink: 0;
}

.mode-desc {
  color: var(--ant-color-text-secondary);
  font-size: 12px;
}

.plan-band-enter-active,
.plan-band-leave-active {
  transition:
    opacity 0.14s cubic-bezier(0.22, 1, 0.36, 1),
    transform 0.14s cubic-bezier(0.22, 1, 0.36, 1);
}

.plan-band-enter-from {
  opacity: 0;
  transform: translateY(3px);
}

.plan-band-leave-to {
  opacity: 0;
  transform: translateY(-3px);
}

.rotate-stepper-group {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  padding-right: 12px;
  border-right: 1px solid var(--ant-color-border-secondary);
}

.rotate-text {
  font-size: 12px;
  color: var(--ant-color-text-secondary);
  font-weight: 500;
}

.rotate-stepper {
  display: inline-flex;
  align-items: center;
  border-radius: 7px;
  border: 1px solid var(--ant-color-border);
  background: var(--ant-color-bg-container);
  overflow: hidden;
}

.rotate-step-btn {
  width: 26px;
  height: 26px;
  padding: 0;
  border-radius: 0;
  color: var(--ant-color-text-secondary);
}

.rotate-step-value {
  min-width: 32px;
  text-align: center;
  font-size: 13px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
  line-height: 26px;
  color: var(--ant-color-text);
  border-left: 1px solid var(--ant-color-border-secondary);
  border-right: 1px solid var(--ant-color-border-secondary);
}

.rotate-day-pills {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  flex: 1;
  min-width: 0;
}

.rotate-day-pill {
  padding: 2px 9px;
  border-radius: 6px;
  font-size: 12px;
  line-height: 20px;
  font-variant-numeric: tabular-nums;
  color: var(--ant-color-text-secondary);
  background: var(--ant-color-bg-container);
  border: 1px solid var(--ant-color-border-secondary);
}

.rotate-range {
  font-size: 11px;
  color: var(--ant-color-text-tertiary);
  white-space: nowrap;
}

.plan-title-display {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

/* 计划表头仅保留「保存中 / 待保存 / 失败」提示，隐藏常驻的「已保存」绿标。 */
.plan-config-card > :deep(.section-header .save-status .pill.saved) {
  display: none;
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

  .rotate-stepper-group {
    padding-right: 0;
    border-right: none;
  }
}
</style>
