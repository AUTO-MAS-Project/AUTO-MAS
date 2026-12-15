<script setup lang="ts">
import { computed } from 'vue'
import { usePanelFieldEdits } from './internal/usePanelFieldEdits'
import { DeclarativeForm } from '@/components/declarative'
import type { DeclarativeHint } from '@/composables/useDeclarativeOptions'
import type { PluginPanelContext } from '@/host/usePluginUiRuntime'

const props = defineProps<{
  panel: PluginPanelContext
  groups: string[]
}>()

const edits = usePanelFieldEdits(() => props.panel)

const selectedGroups = computed(() =>
  props.groups
    .map(name => props.panel.groups.value.find(group => group.name === name))
    .filter((group): group is { name: string; hints: DeclarativeHint[] } => group !== undefined)
)

const mergedValues = computed<Record<string, Record<string, unknown>>>(() => {
  return Object.fromEntries(props.groups.map(name => [name, edits.valuesFor(name)]))
})

const scope = computed(() =>
  props.panel.surface === 'setup'
    ? 'script'
    : props.panel.surface === 'notification'
      ? 'settings'
      : props.panel.surface === 'tools'
        ? 'settings'
        : props.panel.surface
)
const userInfoPreset = computed(() => scope.value === 'user' && props.groups.includes('info'))
function onAction(group: string, hint: DeclarativeHint, value: unknown) {
  if (!hint.field) return
  void props.panel.runAction(group, hint.field, value)
}
</script>

<template>
  <DeclarativeForm
    v-if="selectedGroups.length"
    block-mode
    :user-info-preset="userInfoPreset"
    :groups="selectedGroups"
    :values="mergedValues"
    :errors="panel.fieldErrors.value"
    :uid="panel.target.configUid"
    :plugin-name="panel.mount.pluginName"
    :namespace="`plugins.${panel.mount.pluginName}.config`"
    :scope="scope"
    :disabled="panel.locked.value || panel.busy.value"
    @update:value="edits.update"
    @commit="edits.commit"
    @action="onAction"
  />
</template>
