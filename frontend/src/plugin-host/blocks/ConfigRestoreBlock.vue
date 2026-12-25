<script setup lang="ts">
import { inject } from 'vue'
import ConfigRestoreSection from '@/platform/ui/ConfigRestoreSection.vue'
import type { PluginPanelContext } from '@/plugin-host/runtime/usePluginUiRuntime'
import { configRestoreContextKey } from './configRestoreContext'

withDefaults(
  defineProps<{
    panel: PluginPanelContext
    embedded?: boolean
  }>(),
  { embedded: true }
)

const ctx = inject(configRestoreContextKey, null)
</script>

<template>
  <ConfigRestoreSection
    v-if="ctx && ctx.targets.value.length"
    v-model:open="ctx.open.value"
    :embedded="embedded"
    :targets="ctx.targets.value"
    :api="ctx.api"
    :on-native-view="ctx.onNativeView.value"
    :dirty="ctx.dirty.value"
    :disabled="ctx.disabled.value || panel.locked.value || panel.busy.value"
    :script-name="ctx.scriptName.value"
    :script-id="ctx.scriptId.value"
    :user-id="ctx.userId.value"
  />
</template>
