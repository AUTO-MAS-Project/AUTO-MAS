<script setup lang="ts">
import { computed, ref, watch } from 'vue'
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
const saveDisabled = computed(
  () => props.disabled || props.saving || !props.count || !props.canSave
)
const stateText = computed(() => {
  if (props.saving) return t('core.edit.savingNow')
  if (!props.count) return t('core.edit.saveStateClean')
  return props.failed ? t('core.edit.saveFailedShort') : t('core.edit.saveStateDirty')
})
const state = computed(() => {
  if (props.saving) return 'processing'
  if (!props.count) return 'success'
  return props.failed ? 'error' : 'default'
})
const actionText = computed(() =>
  props.failed ? t('core.edit.retrySave') : t('core.edit.saveNow')
)
const open = ref(false)
watch([() => props.disabled, () => props.count, () => props.saving], () => {
  open.value = false
})
</script>

<template>
  <span class="save-status">
    <span class="save-row">
      <span class="save-label" role="status">
        <a-badge :status="state" />
        <span>{{ stateText }}</span>
      </span>
      <a-popover
        v-model:open="open"
        placement="bottomLeft"
        :trigger="count && !saving ? ['hover', 'focus'] : []"
      >
        <template v-if="count && !saving" #content>
          <div class="save-popover" @keydown.esc="open = false">
            <div class="save-row">
              <strong>{{ t('core.edit.youHaveUnsavedChanges') }}</strong>
              <kbd>Ctrl + S</kbd>
            </div>
            <a-button type="text" size="small" :disabled="disabled" @click="emit('discard')">
              {{ t('core.edit.discardChanges') }}
            </a-button>
          </div>
        </template>
        <a-button
          type="primary"
          ghost
          size="small"
          :danger="failed"
          :disabled="saveDisabled"
          :loading="saving"
          aria-keyshortcuts="Control+s Meta+s"
          @click="!saveDisabled && emit('save')"
          @keydown.esc="open = false"
        >
          {{ actionText }}
        </a-button>
      </a-popover>
    </span>
    <span v-if="failed" class="save-hint">{{ t('core.edit.saveFailureHint') }}</span>
    <span v-else-if="!count || canSave" class="save-hint">{{
      t('core.plugins.unsavedOnLeave')
    }}</span>
  </span>
</template>

<style scoped>
.save-status {
  display: inline-flex;
  flex-direction: column;
  gap: 6px;
  min-width: 0;
  vertical-align: middle;
}
.save-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 12px;
}
.save-label {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  font-size: 13px;
}
.save-hint {
  color: var(--ant-color-text-secondary);
  font-size: 12px;
  line-height: 1.5;
}
.save-popover {
  max-width: min(360px, 78vw);
}
.save-popover > .ant-btn {
  margin-top: 8px;
}
kbd {
  padding-inline: 5px;
  background: var(--ant-color-fill-tertiary);
  border-radius: 4px;
  font-size: 12px;
  white-space: nowrap;
}
</style>
