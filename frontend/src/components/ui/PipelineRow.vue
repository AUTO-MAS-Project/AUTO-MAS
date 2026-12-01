<template>
  <div class="task-row" :class="{ 'is-off': !checked, 'is-expanded': expanded }">
    <div class="row-head">
      <span class="toggle-slot">
        <a-switch
          v-if="toggleable"
          :checked="checked"
          :disabled="disabled"
          :aria-label="name"
          @change="emit('change', $event as boolean)"
        />
      </span>
      <component
        :is="hasDetail ? 'button' : 'div'"
        :type="hasDetail ? 'button' : undefined"
        class="row-main"
        :class="{ 'row-main-static': !hasDetail }"
        :aria-expanded="hasDetail ? expanded : undefined"
        @click="hasDetail && (expanded = !expanded)"
      >
        <span v-if="step !== undefined" class="row-step" aria-hidden="true">{{ step }}</span>
        <span class="row-name">{{ name }}</span>
        <span class="row-summary" :class="{ 'row-summary-rich': $slots.summary }">
          <slot name="summary">{{ summary }}</slot>
        </span>
      </component>
      <div v-if="hasDetail || $slots.actions || hint" class="row-actions">
        <a-tooltip v-if="hint" :title="hint" :trigger="['hover', 'focus']">
          <button type="button" class="row-help" :aria-label="hint">
            <QuestionCircleOutlined />
          </button>
        </a-tooltip>
        <slot name="actions" />
        <button
          v-if="hasDetail"
          type="button"
          class="row-main row-expand"
          :aria-label="name"
          :aria-expanded="expanded"
          @click="expanded = !expanded"
        >
          <DownOutlined class="row-chevron" />
        </button>
      </div>
    </div>
    <div v-if="hasDetail && expanded" class="row-detail">
      <slot />
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref } from 'vue'
import { DownOutlined, QuestionCircleOutlined } from '@ant-design/icons-vue'

withDefaults(
  defineProps<{
    name: string
    step?: number
    summary?: string
    checked: boolean
    disabled?: boolean
    hasDetail?: boolean
    hint?: string
    toggleable?: boolean
  }>(),
  { step: undefined, summary: '', disabled: false, hasDetail: true, hint: '', toggleable: true }
)

const emit = defineEmits<{ change: [checked: boolean] }>()
const expanded = ref(false)
</script>

<style scoped>
.task-row {
  border-bottom: 1px solid var(--ant-color-border-secondary);
}

.task-row:last-child {
  border-bottom: none;
}

.row-head {
  display: flex;
  align-items: center;
  gap: 12px;
  min-height: 52px;
  padding: 6px 4px;
}

.row-main {
  flex: 1;
  display: flex;
  align-items: center;
  gap: 16px;
  min-width: 0;
  min-height: 40px;
  padding: 0 8px;
  border: none;
  border-radius: 6px;
  background: transparent;
  color: inherit;
  font: inherit;
  text-align: left;
  cursor: pointer;
  transition: background 0.2s ease;
}

.row-main-static {
  cursor: default;
}

.row-actions {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 4px;
  min-width: 68px;
  flex-shrink: 0;
}

.row-expand {
  flex: 0 0 32px;
  justify-content: center;
  min-height: 32px;
  padding: 0;
}

.row-main:not(.row-main-static):hover {
  background: var(--ant-color-fill-quaternary);
}

.row-main:focus-visible {
  outline: 2px solid var(--ant-color-primary);
  outline-offset: 1px;
}

.toggle-slot {
  flex: 0 0 44px;
  display: flex;
  align-items: center;
}

.row-step {
  flex: 0 0 auto;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 20px;
  height: 20px;
  border-radius: 50%;
  background: var(--ant-color-fill-secondary);
  color: var(--ant-color-text-secondary);
  font-size: 12px;
  font-weight: 600;
}

.row-help {
  flex: 0 0 28px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-height: 28px;
  padding: 0;
  border: none;
  border-radius: 6px;
  background: transparent;
  color: var(--ant-color-text-tertiary);
  font-size: 14px;
  cursor: help;
}

.row-help:hover {
  color: var(--ant-color-primary);
}

.row-help:focus-visible {
  outline: 2px solid var(--ant-color-primary);
  outline-offset: 1px;
}

.row-name {
  flex: 0 0 auto;
  font-size: 15px;
  font-weight: 600;
  color: var(--ant-color-text);
}

.is-off .row-name {
  color: var(--ant-color-text-secondary);
}

.row-summary {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 13px;
  color: var(--ant-color-text-secondary);
}

.row-summary-rich {
  overflow: visible;
  white-space: normal;
}

.row-chevron {
  flex: 0 0 auto;
  font-size: 12px;
  color: var(--ant-color-text-tertiary);
  transition: transform 0.2s ease;
}

.is-expanded .row-chevron {
  transform: rotate(180deg);
}

.row-detail {
  padding: 4px 8px 16px 68px;
}

@media (max-width: 768px) {
  .row-main {
    flex-wrap: wrap;
    gap: 4px 12px;
  }

  .row-summary {
    flex: 1 0 100%;
  }

  .row-detail {
    padding-left: 8px;
  }
}
</style>
