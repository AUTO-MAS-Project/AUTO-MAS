<script setup lang="ts">
import { computed } from 'vue'
import { createReusableTemplate } from '@vueuse/core'
import { useI18n } from 'vue-i18n'
import { DeclarativeForm } from '@/components/declarative'
import GameBindingFields from '@/components/blocks/internal/GameBindingFields.vue'
import PluginUiMount from '@/host/PluginUiMount.vue'
import ScriptMaintenance from '@/components/blocks/internal/ScriptMaintenance.vue'
import ScriptHooksFields from '@/components/blocks/internal/ScriptHooksFields.vue'
import WebhookManager from '@/components/blocks/internal/WebhookManager.vue'
import { compatibleWheel } from '@/utils/pluginScriptTypes'
import type { useDeclarativeConfigEditor } from './useDeclarativeConfigEditor'

const SCRIPT_HOOK_FIELDS = new Set([
  'IfScriptBeforeTask',
  'ScriptBeforeTask',
  'IfScriptAfterTask',
  'ScriptAfterTask',
])
const USER_INFO_FIELD_ORDER = ['Name', 'Status', 'RemainedDay', 'Id', 'Password', 'Notes']

const props = defineProps<{
  editor: ReturnType<typeof useDeclarativeConfigEditor>
  mode: 'script' | 'user' | 'plan'
  scriptType: string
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
  busy,
  canSave,
  canSubmit,
  commitField,
  configUid,
  creatingUser,
  draft,
  groups,
  hasWebhooks,
  loading,
  native,
  refreshWheel,
  reload,
  runAction,
  runningKey,
  save,
  saving,
  startNative,
  tables,
  ui,
  context,
  wheelEditor,
  wheelTarget,
} = props.editor

function normalizeUserInfoGroup(group: (typeof groups.value)[number]) {
  if (props.mode !== 'user' || group.name !== 'Info') return group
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
  const infoGroup = groups.value.find(group => group.name === 'Info')
  return Boolean(infoGroup?.hints.some(hint => hint.field && SCRIPT_HOOK_FIELDS.has(hint.field)))
})

const groupsFor = (names: string[], stripUserHooks = false) =>
  names
    .map(name => groups.value.find(group => group.name === name))
    .filter(g => g !== undefined)
    .map(group => (stripUserHooks ? normalizeUserInfoGroup(group) : group))
    .filter(group => group.hints.length > 0)

type RenderedBlock =
  | { kind: 'host'; name: string; maintenanceTargets?: 'script' | 'account' | 'both' | null }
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
      if (hasUserScriptHooks.value && !hooksInserted && block.groups.includes('Notify')) {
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
          maintenanceTargets: block.maintenanceTargets,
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
      :message="
        t('bootstrap.apiErrors.pluginPanelFallback', '插件界面不可用，已切换到内置编辑器。')
      "
    />
    <DeclarativeForm
      v-if="formGroups.length"
      block-mode
      :groups="formGroups"
      :options="blockOptions"
      :tables="tables"
      :sections="ui?.sections ?? {}"
      :values="draft.values"
      :errors="draft.errors.value"
      :uid="configUid"
      :namespace="context?.i18nNamespace ?? ''"
      :scope="mode"
      :disabled="locked || busy || loading"
      :active-fields="activeFields"
      :running-key="runningKey"
      @update:value="draft.update"
      @commit="commitField"
      @action="runAction"
    />
  </DefineForm>
  <a-flex class="config-block-list" vertical :gap="24">
    <template
      v-for="(block, index) in blocks"
      :key="block.kind === 'plugin' ? block.pageId : `${block.kind}-${index}`"
    >
      <template v-if="block.kind === 'host'">
        <GameBindingFields
          v-if="block.name === 'game_binding' && scriptId"
          variant="section"
          :script-id="scriptId"
        />
        <div
          v-else-if="
            block.name === 'native_session' && context?.nativeSession && !native.taskId.value
          "
        >
          <a-button
            :disabled="busy || loading || !!activeFields.length"
            :loading="native.configLoading.value"
            @click="startNative"
          >
            {{
              context.nativeSession === 'view'
                ? t('core.scheduler.mode.scriptView')
                : t('core.edit.openConfigWindow', { script: scriptType })
            }}
          </a-button>
        </div>
        <ScriptMaintenance
          v-else-if="block.name === 'maintenance' && mode === 'script'"
          :script-id="scriptId"
          :targets="block.maintenanceTargets ?? 'account'"
          :disabled="locked || busy || loading"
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
        :values="draft.values.Info ?? {}"
        :errors="draft.errors.value"
        :disabled="locked || busy || loading"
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
    <a-flex
      v-if="!context?.autoSave || setupMode || draft.dirtyCount.value"
      justify="end"
      align="center"
      gap="small"
    >
      <span v-if="draft.dirtyCount.value" class="unsaved-count">{{
        t('core.plugins.unsavedCount', { count: draft.dirtyCount.value })
      }}</span>
      <a-button :loading="loading" :disabled="locked || busy || loading" @click="reload">
        {{ t('core.plugins.reload') }}
      </a-button>
      <a-button
        type="primary"
        :loading="saving || creatingUser"
        :disabled="locked || (setupMode ? !canSubmit : !canSave)"
        @click="setupMode ? emit('finish') : save()"
      >
        {{ setupMode ? t('core.taskboard.complete') : t('core.plugins.save') }}
      </a-button>
    </a-flex>
  </a-flex>
</template>

<style scoped>
.config-block-list > :deep(:is(.game-binding-card, .webhook-manager)) {
  margin-block: 0;
}

.unsaved-count {
  margin-inline-end: auto;
}
</style>
