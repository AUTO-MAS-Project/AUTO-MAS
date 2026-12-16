<script setup lang="ts">
import { ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'

const props = defineProps<{
  count: number
  saving: boolean
  failed: boolean
  disabled: boolean
  canSave: boolean
}>()
const emit = defineEmits<{ save: []; discard: [] }>()
const { t } = useI18n()
const open = ref(false)
watch(
  () => props.disabled,
  () => {
    open.value = false
  }
)
</script>

<template>
  <span class="save-status" role="status">
    <span v-if="saving" class="pill saving">
      <a-spin size="small" /><span>{{ t('core.edit.savingNow') }}</span>
    </span>
    <span v-else-if="!count" class="pill saved">
      <i /><span>{{ t('core.edit.saveStateClean') }}</span>
    </span>
    <a-popover v-else v-model:open="open" placement="bottomLeft" :trigger="['hover', 'focus']">
      <template #content>
        <div class="save-popover" @keydown.esc="open = false">
          <div class="save-row">
            <strong>{{ t('core.plugins.unsavedCount', { count }) }}</strong>
            <kbd>Ctrl + S</kbd>
          </div>
          <p v-if="!failed && canSave">{{ t('core.plugins.unsavedOnLeave') }}</p>
          <div class="save-row">
            <a-button
              type="link"
              size="small"
              :disabled="disabled || !canSave"
              @click="emit('save')"
            >
              {{ t('core.plugins.save') }}
            </a-button>
            <a-button type="text" size="small" :disabled="disabled" @click="emit('discard')">
              {{ t('core.edit.discardChanges') }}
            </a-button>
          </div>
        </div>
      </template>
      <button
        type="button"
        class="pill pending"
        :class="{ failed }"
        :aria-label="t('core.plugins.unsavedCount', { count }) + ' · ' + t('core.plugins.save')"
        :aria-disabled="disabled || !canSave"
        aria-keyshortcuts="Control+s Meta+s"
        @click="!disabled && canSave && emit('save')"
        @keydown.esc="open = false"
      >
        <i />
        <span>{{ failed ? t('core.edit.failed') : t('core.edit.saveStateDirty') }}</span>
      </button>
    </a-popover>
  </span>
</template>

<style scoped>
.save-status {
  display: inline-flex;
  flex: none;
  width: 76px;
  height: 30px;
  vertical-align: middle;
}
.save-status:is(:lang(de), :lang(sv)) {
  width: 120px;
}
.pill {
  display: grid;
  grid-template-columns: 14px 1fr;
  place-items: center;
  gap: 2px;
  box-sizing: border-box;
  width: 100%;
  height: 100%;
  padding: 0 5px;
  border: 1px solid transparent;
  border-radius: 18px;
  font-weight: 500;
  font-family: inherit;
  font-size: 12px;
  line-height: 1.3;
  white-space: nowrap;
}
.pill > i {
  width: 9px;
  height: 9px;
  border-radius: 50%;
  background: currentColor;
  box-shadow: 0 0 0 3px color-mix(in srgb, currentColor 18%, transparent);
}
.pending:focus-visible {
  outline: 2px solid var(--ant-color-primary);
}
.pending[aria-disabled='true'] {
  cursor: default;
}
.pending {
  cursor: pointer;
  color: color-mix(in srgb, var(--ant-color-warning) 55%, var(--ant-color-text));
  background: var(--ant-color-warning-bg);
  border-color: var(--ant-color-warning-border);
}
.pending:hover {
  background: var(--ant-color-warning-bg-hover);
}
.pending i {
  color: var(--ant-color-warning);
}
.pending.failed {
  color: color-mix(in srgb, var(--ant-color-error) 62%, var(--ant-color-text));
  background: var(--ant-color-error-bg);
  border-color: var(--ant-color-error-border);
}
.pending.failed i {
  color: var(--ant-color-error);
}
.pending.failed:hover {
  background: var(--ant-color-error-bg-hover);
}
.saving {
  color: var(--ant-color-primary);
  background: var(--ant-color-primary-bg);
}
.saved {
  color: color-mix(in srgb, var(--ant-color-success) 60%, var(--ant-color-text));
  background: var(--ant-color-success-bg);
}
.saved i {
  color: var(--ant-color-success);
}
.save-popover {
  max-width: min(300px, 78vw);
}
.save-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}
.save-row:last-child {
  margin-top: 10px;
  border-top: 1px solid var(--ant-color-split);
  padding-top: 8px;
}
.save-popover p {
  margin: 6px 0 10px;
  color: var(--ant-color-text-secondary);
}
kbd {
  padding-inline: 5px;
  background: var(--ant-color-fill-tertiary);
  border-radius: 4px;
  font-size: 12px;
  white-space: nowrap;
}
</style>
