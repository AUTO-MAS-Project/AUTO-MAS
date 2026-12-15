<script setup lang="ts">
import { computed } from 'vue'
import { createReusableTemplate } from '@vueuse/core'
import { useI18n } from 'vue-i18n'
import { DeclarativeForm } from '@/components/declarative'
import GameBindingFields from '@/components/blocks/internal/GameBindingFields.vue'
import PluginUiMount from '@/host/PluginUiMount.vue'

import ScriptHooksFields from '@/components/blocks/internal/ScriptHooksFields.vue'
import WebhookManager from '@/components/blocks/internal/WebhookManager.vue'
import { compatibleWheel } from '@/utils/pluginScriptTypes'
import type { useDeclarativeConfigEditor } from './useDeclarativeConfigEditor'

const SCRIPT_HOOK_FIELDS = new Set([
  'if_script_before_task',
  'script_before_task',
  'if_script_after_task',
  'script_after_task',
])
const USER_INFO_FIELD_ORDER = ['name', 'enabled', 'remained_day', 'id', 'password', 'notes']

const props = defineProps<{
  editor: ReturnType<typeof useDeclarativeConfigEditor>
  mode: 'script' | 'user' | 'plan'
  scriptId: string
  userId: string
  locked: boolean
  setupMode: boolean
}>()
const emit = defineEmits<{ finish: [] }>()
const { t } = useI18n()
const {
  activeFields,
  blockOptions,
  formBusy,
  canSubmit,
  commitField,
  configUid,
  creatingUser,
  draft,
  groups,
  hasWebhooks,
  loading,
  refreshWheel,
  runAction,
  runningKey,
  saving,
  tables,
  ui,
  context,
  wheelEditor,
  wheelTarget,
} = props.editor

function normalizeUserInfoGroup(group: (typeof groups.value)[number]) {
  if (props.mode !== 'user' || group.name !== 'info') return group
  const hints = group.hints
    .filter(hint => !hint.field || !SCRIPT_HOOK_FIELDS.has(hint.field))
    .slice()
    .sort((a, b) => {
      const ia = USER_INFO_FIELD_ORDER.indexOf(a.field ?? '')
      const ib = USER_INFO_FIELD_ORDER.indexOf(b.field ?? '')
      if (ia !== -1 && ib !== -1) return ia - ib
      if (ia !== -1) return -1
      if (ib !== -1) return 1
      return 0
    })
  return { ...group, hints }
}

const hasUserScriptHooks = computed(() => {
  if (props.mode !== 'user') return false
  const infoGroup = groups.value.find(group => group.name === 'info')
  return Boolean(infoGroup?.hints.some(hint => hint.field && SCRIPT_HOOK_FIELDS.has(hint.field)))
})

const groupsFor = (names: string[], stripUserHooks = false) =>
  names
    .map(name => groups.value.find(group => group.name === name))
    .filter(g => g !== undefined)
    .map(group => (stripUserHooks ? normalizeUserInfoGroup(group) : group))
    .filter(group => group.hints.length > 0)

type RenderedBlock =
  | { kind: 'host'; name: string }
  | { kind: 'declarative'; visibleGroups: typeof groups.value }
  | {
      kind: 'plugin'
      pageId: string
      wheel: ReturnType<typeof compatibleWheel>
      visibleGroups: typeof groups.value
      fallbackGroups: typeof groups.value
    }
  | { kind: 'user_script_hooks' }

const blocks = computed<RenderedBlock[]>(() => {
  const list: RenderedBlock[] = []
  let hooksInserted = false
  for (const block of context.value?.blocks ?? []) {
    if (block.kind === 'plugin') {
      list.push({
        kind: 'plugin',
        pageId: block.pageId,
        wheel: compatibleWheel(block.mount),
        visibleGroups: groupsFor(block.fallbackGroups),
        fallbackGroups: groupsFor(block.fallbackGroups, true),
      })
    } else if (block.kind === 'declarative') {
      if (hasUserScriptHooks.value && !hooksInserted && block.groups.includes('notify')) {
        list.push({ kind: 'user_script_hooks' })
        hooksInserted = true
      }
      const visibleGroups = groupsFor(block.groups, true)
      if (visibleGroups.length) list.push({ kind: 'declarative', visibleGroups })
    } else if (block.kind === 'host') {
      if (hasUserScriptHooks.value && !hooksInserted && block.name === 'webhooks') {
        list.push({ kind: 'user_script_hooks' })
        hooksInserted = true
      }
      if (block.name !== 'config_restore') {
        list.push({
          kind: 'host',
          name: block.name,
        })
      }
    }
  }
  if (hasUserScriptHooks.value && !hooksInserted) {
    list.push({ kind: 'user_script_hooks' })
  }
  return list
})

const wheelFor = (pageId: string) => {
  const match = blocks.value.find(
    (block): block is Extract<RenderedBlock, { kind: 'plugin' }> =>
      block.kind === 'plugin' && block.pageId === pageId
  )
  return match?.wheel
}

const [DefineForm, BlockForm] = createReusableTemplate<{
  formGroups: typeof groups.value
  notice?: boolean
}>({ inheritAttrs: false })
</script>

<template>
  <DefineForm v-slot="{ formGroups, notice }">
    <a-alert
      v-if="notice"
      type="info"
      show-icon
      :message="t('bootstrap.apiErrors.pluginPanelFallback', '插件界面不可用，已切换到预设界面。')"
    />
    <DeclarativeForm
      v-if="formGroups.length"
      block-mode
      :user-info-preset="mode === 'user'"
      :groups="formGroups"
      :options="blockOptions"
      :tables="tables"
      :sections="ui?.sections ?? {}"
      :values="draft.values"
      :errors="draft.errors.value"
      :uid="configUid"
      :namespace="context?.i18nNamespace ?? ''"
      :scope="mode"
      :disabled="locked || formBusy || loading"
      :active-fields="activeFields"
      :running-key="runningKey"
      @update:value="draft.update"
      @commit="commitField"
      @action="runAction"
    >
      <template v-if="mode !== 'plan'" #group-game>
        <GameBindingFields
          variant="section"
          :script-id="scriptId"
          :namespace="context?.i18nNamespace ?? undefined"
        />
      </template>
    </DeclarativeForm>
  </DefineForm>
  <a-flex class="config-block-list" vertical :gap="32">
    <template
      v-for="(block, index) in blocks"
      :key="block.kind === 'plugin' ? block.pageId : `${block.kind}-${index}`"
    >
      <template v-if="block.kind === 'host'">
        <GameBindingFields
          v-if="block.name === 'game_binding' && scriptId"
          variant="section"
          :script-id="scriptId"
          :namespace="context?.i18nNamespace ?? undefined"
        />
        <WebhookManager
          v-else-if="block.name === 'webhooks' && mode === 'user' && hasWebhooks"
          :key="userId"
          mode="user"
          :script-id="scriptId"
          :user-id="userId"
        />
      </template>
      <ScriptHooksFields
        v-else-if="block.kind === 'user_script_hooks'"
        :values="draft.values.info ?? {}"
        :namespace="context?.i18nNamespace ?? undefined"
        :hints="groups.find(group => group.name === 'info')?.hints"
        :errors="draft.errors.value"
        :disabled="locked || formBusy || loading"
        @update:value="draft.update"
        @commit="commitField"
      />
      <BlockForm v-else-if="block.kind === 'declarative'" :form-groups="block.visibleGroups" />
      <template v-else-if="block.kind === 'plugin'">
        <PluginUiMount
          v-if="block.wheel"
          :mount="block.wheel"
          :target="wheelTarget"
          :editor="wheelEditor(locked, () => wheelFor(block.pageId), block.visibleGroups)"
          :refresh="() => refreshWheel(() => wheelFor(block.pageId))"
        >
          <template #fallback>
            <BlockForm :form-groups="block.fallbackGroups" :notice="true" />
          </template>
        </PluginUiMount>
        <BlockForm v-else :form-groups="block.fallbackGroups" :notice="true" />
      </template>
    </template>
    <a-flex v-if="setupMode" justify="end" align="center" gap="small">
      <a-button
        type="primary"
        :loading="saving || creatingUser"
        :disabled="locked || !canSubmit"
        @click="emit('finish')"
      >
        {{ t('core.taskboard.complete') }}
      </a-button>
    </a-flex>
  </a-flex>
</template>

<style scoped>
.config-block-list > :deep(:is(.game-binding-card, .webhook-manager, .config-script-hooks)) {
  margin-block: 0;
}
</style>
