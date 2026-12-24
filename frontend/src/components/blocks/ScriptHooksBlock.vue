<script setup lang="ts">
import { computed, reactive } from 'vue'
import ScriptHooksFields from './internal/ScriptHooksFields.vue'
import type { PluginPanelContext } from '@/host/usePluginUiRuntime'
import { useAccountPanel } from './internal/legacyAccount'
import { saveBlockField } from './internal/saveBlockField'

const props = defineProps<{ panel: PluginPanelContext }>()
const { account } = useAccountPanel(() => props.panel)
const pending = reactive<Record<string, unknown>>({})

const infoValues = computed<Record<string, unknown>>(() => ({
  ...((account.value.values.value.info as Record<string, unknown> | undefined) ?? {}),
  ...pending,
}))

function onUpdate(_group: string, field: string, value: unknown) {
  if (!props.panel.checkpoint) pending[field] = value
  void account.value.saveConfig([{ group: 'info', field, value }], 'draft')
}

async function onCommit(_group: string, field: string) {
  if (props.panel.editPhase) return
  const value = field in pending ? pending[field] : infoValues.value[field]
  delete pending[field]
  await saveBlockField(account.value, { group: 'info', field, value })
}
</script>

<template>
  <ScriptHooksFields
    :values="infoValues"
    :namespace="`plugins.${panel.mount.pluginName}.config`"
    :hints="account.groups.value.find(group => group.name === 'info')?.hints ?? []"
    :errors="account.fieldErrors.value"
    :disabled="panel.locked.value || panel.busy.value"
    @update:value="onUpdate"
    @commit="onCommit"
  />
</template>
