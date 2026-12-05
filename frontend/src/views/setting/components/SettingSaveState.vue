<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import { CheckCircleFilled, ExclamationCircleFilled } from '@ant-design/icons-vue'
import { useSettingSaveState } from '../useSettingSaveState'

/** 设置页头部的即时保存反馈：保存中 / 已保存 / 保存失败并可重试。 */
const { t } = useI18n()
const { state, retry } = useSettingSaveState()
</script>

<template>
  <div
    v-if="state.phase !== 'idle'"
    class="setting-save-state"
    :class="`is-${state.phase}`"
    role="status"
    aria-live="polite"
    :aria-busy="state.phase === 'saving'"
  >
    <template v-if="state.phase === 'saving'">
      <a-spin size="small" />
      <span>{{ t('core.edit.savingNow') }}</span>
    </template>
    <template v-else-if="state.phase === 'saved'">
      <CheckCircleFilled aria-hidden="true" />
      <span>{{ t('core.misc.saved') }}</span>
    </template>
    <template v-else>
      <ExclamationCircleFilled aria-hidden="true" />
      <span>{{ t('core.setting.toast.saveFailed') }}</span>
      <a-button type="link" size="small" @click="retry">{{ t('core.common.retry') }}</a-button>
    </template>
  </div>
</template>

<style scoped>
.setting-save-state {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-height: 28px;
  color: var(--ant-color-text-secondary);
  font-size: 12px;
  line-height: 20px;
}

.setting-save-state.is-saved {
  color: var(--ant-color-success);
}

.setting-save-state.is-failed {
  color: var(--ant-color-error);
}
</style>
