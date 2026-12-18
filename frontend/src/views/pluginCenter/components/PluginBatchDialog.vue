<script setup lang="ts">
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import AppModal from '@/components/ui/AppModal.vue'
import PluginConflictPanel from '@/components/app/PluginConflictPanel.vue'
import { navigateTo } from '@/router'
import type { PluginBatchController } from '../usePluginBatch'

const { batch } = defineProps<{ batch: PluginBatchController }>()
const { t } = useI18n()
const policy = ref<'wait' | 'stop'>('wait')
const editable = computed(() => ['idle', 'cancelled', 'failed'].includes(batch.state.value.phase))
const canCancel = computed(() => ['applying', 'planning'].includes(batch.state.value.phase))
const hasUnverified = computed(() =>
  batch.state.value.items?.some(item => item.status === 'failed' || item.status === 'unverified')
)
function openRepair() {
  if (batch.state.value.canEnterRepair) void navigateTo('/initialization')
  else void window.electronAPI.appRestart()
}
</script>

<template>
  <AppModal
    :open="batch.open.value"
    :title="t('bootstrap.pluginBatch.title')"
    footer="none"
    :mask-closable="false"
    :closable="!batch.running.value"
    :keyboard="!batch.running.value"
    @cancel="batch.edit"
  >
    <p v-if="batch.state.value.operationId">
      {{ t('bootstrap.pluginBatch.operation', { id: batch.state.value.operationId }) }}
    </p>
    <template v-if="editable">
      <ul>
        <li v-for="item in batch.draft.value.installs" :key="item.pluginName">
          {{ item.pluginName }} → {{ item.version }}
          <a-button type="link" @click="batch.remove(item.pluginName)">
            {{ t('bootstrap.pluginBatch.remove') }}
          </a-button>
        </li>
        <li v-for="name in batch.draft.value.uninstalls" :key="name">
          {{ t('bootstrap.pluginConflict.uninstallPreview') }} · {{ name }}
          <a-button type="link" @click="batch.remove(name)">
            {{ t('bootstrap.pluginBatch.remove') }}
          </a-button>
        </li>
      </ul>
      <PluginConflictPanel
        v-if="batch.state.value.report"
        :report="batch.state.value.report"
        :uninstall-choices="batch.state.value.report.choices"
        :request-preview="batch.preview"
        allow-cleared-selection
      />
      <a-alert
        v-else-if="batch.state.value.phase === 'failed'"
        type="error"
        :message="batch.state.value.message"
      />
      <a-button type="primary" :disabled="!batch.count.value" @click="batch.preview()">
        {{ t('bootstrap.pluginBatch.preview') }}
      </a-button>
    </template>
    <template v-else-if="batch.state.value.phase === 'confirm'">
      <PluginConflictPanel
        :uninstall-choices="batch.state.value.plan?.choices"
        :changes="batch.state.value.plan?.changes"
      />
      <a-alert
        v-if="batch.draft.value.uninstalls.length"
        type="info"
        :message="t('bootstrap.pluginBatch.preserveData')"
      />
      <p>
        {{ t('bootstrap.pluginBatch.taskCount', { count: batch.state.value.taskCount ?? '?' }) }}
      </p>
      <p v-if="batch.state.value.hasBackgroundWork">
        {{ t('bootstrap.pluginBatch.background') }}
      </p>
      <a-radio-group v-model:value="policy">
        <a-radio value="wait">{{ t('bootstrap.pluginBatch.wait') }}</a-radio>
        <a-radio value="stop">{{ t('bootstrap.pluginBatch.stop') }}</a-radio>
      </a-radio-group>
      <div class="batch-controls">
        <a-button @click="batch.edit">{{ t('bootstrap.pluginBatch.edit') }}</a-button>
        <a-button type="primary" @click="batch.confirm(policy)">
          {{ t('bootstrap.pluginBatch.apply') }}
        </a-button>
      </div>
    </template>
    <template v-else-if="batch.state.value.phase === 'done'">
      <a-alert
        :type="hasUnverified ? 'warning' : 'success'"
        :message="t(hasUnverified ? 'bootstrap.pluginBatch.partial' : 'bootstrap.pluginBatch.done')"
      />
      <ul>
        <li v-for="item in batch.state.value.items" :key="item.pluginName">
          {{ item.pluginName }} · {{ t(`bootstrap.pluginBatch.item.${item.status}`) }}
          <small v-if="item.detail">{{ item.detail }}</small>
        </li>
      </ul>
      <a-button @click="batch.edit">{{ t('bootstrap.comp.close') }}</a-button>
    </template>
    <template v-else-if="batch.state.value.phase === 'rolled_back'">
      <a-alert
        type="warning"
        :message="t('bootstrap.pluginBatch.rolledBack')"
        :description="batch.state.value.message"
      />
      <a-button @click="batch.edit">{{ t('bootstrap.comp.close') }}</a-button>
    </template>
    <template v-else-if="batch.state.value.phase === 'repair'">
      <PluginConflictPanel :report="batch.state.value.report" />
      <a-alert
        type="error"
        :message="t('bootstrap.pluginBatch.repair')"
        :description="batch.state.value.message"
      />
      <a-button type="primary" @click="openRepair">
        {{
          t(
            batch.state.value.canEnterRepair
              ? 'bootstrap.pluginBatch.openRepair'
              : 'bootstrap.misc.restartApp'
          )
        }}
      </a-button>
    </template>
    <template v-else>
      <a-alert type="info" show-icon :message="batch.state.value.message" />
      <a-button v-if="canCancel" @click="batch.cancel">
        {{ t('core.common.cancel') }}
      </a-button>
    </template>
  </AppModal>
</template>

<style scoped>
.batch-controls {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 16px;
}
</style>
