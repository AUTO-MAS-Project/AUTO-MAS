<script setup lang="ts">
import { computed, inject, provide, reactive } from 'vue'
import { DeclarativeForm } from '@/plugin-panel/declarative'
import type { DeclarativeHint } from '@/plugin-panel/declarative/useDeclarativeOptions'
import type { PluginPanelContext } from '../contract'
import { PANEL_CONTEXT_KEY, PANEL_REGISTRY_KEY, type PanelRegistry } from '../composition/registry'
import { commitAccountFieldKey, saveBlockField } from '../widgets/saveBlockField'

const props = defineProps<{
  panel: PluginPanelContext
  groups: string[]
  registry?: PanelRegistry
}>()

provide(PANEL_CONTEXT_KEY, props.panel)
if (props.registry) provide(PANEL_REGISTRY_KEY, props.registry)

const pending = reactive<Record<string, Record<string, unknown>>>({})
const commitAccountField = inject(commitAccountFieldKey, null)

const selectedGroups = computed(() =>
  props.groups
    .map(name => props.panel.groups.value.find(group => group.name === name))
    .filter((group): group is { name: string; hints: DeclarativeHint[] } => group !== undefined)
)

const mergedValues = computed<Record<string, Record<string, unknown>>>(() => {
  const base = props.panel.values.value
  const result: Record<string, Record<string, unknown>> = {}
  for (const name of props.groups) {
    result[name] = {
      ...((base[name] as Record<string, unknown> | undefined) ?? {}),
      ...(pending[name] ?? {}),
    }
  }
  return result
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
function onUpdate(group: string, field: string, value: unknown) {
  if (!props.panel.checkpoint) {
    if (!pending[group]) pending[group] = {}
    pending[group][field] = value
  }
  void props.panel.saveConfig([{ group, field, value }], 'draft')
}

async function onCommit(group: string, field: string) {
  if (props.panel.editPhase) return commitAccountField?.(group, field, props.panel)
  const value =
    pending[group] && field in pending[group]
      ? pending[group][field]
      : mergedValues.value[group]?.[field]
  if (pending[group]) delete pending[group][field]
  await saveBlockField(props.panel, { group, field, value })
}

function onAction(group: string, hint: DeclarativeHint) {
  if (!hint.field) return
  void props.panel.runAction(group, hint.field)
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
    @update:value="onUpdate"
    @commit="onCommit"
    @action="onAction"
  />
</template>
