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
const saveDisabled = computed(() => props.disabled || !props.canSave)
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
    <a-tag v-if="saving" color="processing" :bordered="false" class="save-tag">
      <a-spin size="small" />
      <span>{{ t('core.edit.savingNow') }}</span>
    </a-tag>
    <a-tag v-else-if="!count" color="success" :bordered="false" class="save-tag">
      <a-badge status="success" class="save-badge" aria-hidden="true" />
      <span>{{ t('core.edit.saveStateClean') }}</span>
    </a-tag>
    <a-popover v-else v-model:open="open" placement="bottomLeft" :trigger="['hover', 'focus']">
      <template #content>
        <div class="save-popover" @keydown.esc="open = false">
          <div class="save-row">
            <strong>{{ t('core.edit.youHaveUnsavedChanges') }}</strong>
            <a-typography-text keyboard>Ctrl + S</a-typography-text>
          </div>
          <p v-if="!failed && canSave">{{ t('core.plugins.unsavedOnLeave') }}</p>
          <div class="save-row">
            <a-button type="link" size="small" :disabled="saveDisabled" @click="emit('save')">
              {{ t('core.plugins.save') }}
            </a-button>
            <a-button type="text" size="small" :disabled="disabled" @click="emit('discard')">
              {{ t('core.edit.discardChanges') }}
            </a-button>
          </div>
        </div>
      </template>
      <a-tag
        :color="failed ? 'error' : 'warning'"
        :bordered="false"
        class="save-tag save-tag--interactive"
        :class="{ 'save-tag--disabled': saveDisabled }"
        role="button"
        :tabindex="saveDisabled ? -1 : 0"
        :aria-label="t('core.edit.youHaveUnsavedChanges') + ' · ' + t('core.plugins.save')"
        :aria-disabled="saveDisabled"
        aria-keyshortcuts="Control+s Meta+s"
        @click="!saveDisabled && emit('save')"
        @keydown.enter.prevent="!saveDisabled && emit('save')"
        @keydown.space.prevent="!saveDisabled && emit('save')"
        @keydown.esc="open = false"
      >
        <a-badge :status="failed ? 'error' : 'warning'" class="save-badge" aria-hidden="true" />
        <span>{{ failed ? t('core.edit.failed') : t('core.edit.saveStateDirty') }}</span>
      </a-tag>
    </a-popover>
  </span>
</template>

<style scoped>
.save-status {
  display: inline-flex;
  flex: none;
  align-items: center;
  vertical-align: middle;
}

.save-tag {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 28px;
  margin-inline-end: 0;
  padding-inline: 10px;
}

.save-tag--interactive {
  cursor: pointer;
}

.save-tag--interactive:focus-visible {
  outline: 2px solid var(--ant-color-primary);
  outline-offset: 1px;
}

.save-tag--disabled {
  cursor: default;
}

.save-badge {
  line-height: 1;
}

.save-badge :deep(.ant-badge-status-text) {
  display: none;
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
  padding-top: 8px;
  border-top: 1px solid var(--ant-color-split);
}

.save-popover p {
  margin: 6px 0 10px;
  color: var(--ant-color-text-secondary);
}
</style>
