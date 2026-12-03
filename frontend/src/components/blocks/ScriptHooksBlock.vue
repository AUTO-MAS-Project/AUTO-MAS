<script setup lang="ts">
import { computed, reactive } from 'vue'
import UserScriptHooksSection from '@/views/configEditor/UserScriptHooksSection.vue'
import type { PluginPanelContext } from '@/host/usePluginUiRuntime'

const props = defineProps<{ panel: PluginPanelContext }>()
const pending = reactive<Record<string, unknown>>({})

const infoValues = computed<Record<string, unknown>>(() => ({
  ...((props.panel.values.value.Info as Record<string, unknown> | undefined) ?? {}),
  ...pending,
}))

function onUpdate(_group: string, field: string, value: unknown) {
  pending[field] = value
  void props.panel.saveConfig([{ group: 'Info', field, value }], 'draft')
}

async function onCommit(_group: string, field: string) {
  const value = field in pending ? pending[field] : infoValues.value[field]
  delete pending[field]
  await props.panel.saveConfig([{ group: 'Info', field, value }], 'commit')
}
</script>

<template>
  <UserScriptHooksSection
    :values="infoValues"
    :errors="panel.fieldErrors.value"
    :disabled="panel.locked.value || panel.busy.value"
    @update:value="onUpdate"
    @commit="onCommit"
  />
</template>
