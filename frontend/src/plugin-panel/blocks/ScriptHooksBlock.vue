<script setup lang="ts">
import { computed, reactive } from 'vue'
import ScriptHooksFields from '../widgets/ScriptHooksFields.vue'
import type { PluginPanelContext } from '@/plugin-panel/runtime/usePluginUiRuntime'
import { saveBlockField } from '../widgets/saveBlockField'

const props = defineProps<{ panel: PluginPanelContext }>()
const pending = reactive<Record<string, unknown>>({})

const infoValues = computed<Record<string, unknown>>(() => ({
  ...((props.panel.values.value.info as Record<string, unknown> | undefined) ?? {}),
  ...pending,
}))

function onUpdate(_group: string, field: string, value: unknown) {
  if (!props.panel.checkpoint) pending[field] = value
  void props.panel.saveConfig([{ group: 'info', field, value }], 'draft')
}

async function onCommit(_group: string, field: string) {
  if (props.panel.editPhase) return
  const value = field in pending ? pending[field] : infoValues.value[field]
  delete pending[field]
  await saveBlockField(props.panel, { group: 'info', field, value })
}
</script>

<template>
  <ScriptHooksFields
    :values="infoValues"
    :namespace="`plugins.${panel.mount.pluginName}.config`"
    :hints="panel.groups.value.find(group => group.name === 'info')?.hints ?? []"
    :errors="panel.fieldErrors.value"
    :disabled="panel.locked.value || panel.busy.value"
    @update:value="onUpdate"
    @commit="onCommit"
  />
</template>
