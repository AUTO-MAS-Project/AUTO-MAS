<script setup lang="ts">
import { computed } from 'vue'
import { usePanelFieldEdits } from './internal/usePanelFieldEdits'
import ScriptHooksFields from './internal/ScriptHooksFields.vue'
import type { PluginPanelContext } from '@/host/usePluginUiRuntime'

const props = defineProps<{ panel: PluginPanelContext }>()
const edits = usePanelFieldEdits(() => props.panel)
const infoValues = computed(() => edits.valuesFor('info'))
</script>

<template>
  <ScriptHooksFields
    :values="infoValues"
    :namespace="`plugins.${panel.mount.pluginName}.config`"
    :hints="panel.groups.value.find(group => group.name === 'info')?.hints ?? []"
    :errors="panel.fieldErrors.value"
    :disabled="panel.locked.value || panel.busy.value"
    @update:value="edits.update"
    @commit="edits.commit"
  />
</template>
