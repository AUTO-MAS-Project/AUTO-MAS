<script setup lang="ts">
import { computed, nextTick, provide, ref, watch } from 'vue'
import { createReusableTemplate } from '@vueuse/core'
import { useI18n } from 'vue-i18n'
import { onBeforeRouteLeave, onBeforeRouteUpdate, useRoute, useRouter } from 'vue-router'
import { ConfigEditShell, StateView } from '@/components/ui'
import { DeclarativeForm } from '@/components/declarative'
import ConfigLockPanel from '@/components/ConfigLockPanel.vue'
import PluginUiMount from '@/host/PluginUiMount.vue'
import WebhookManager from '@/components/blocks/internal/WebhookManager.vue'
import ConfigRestoreSection from '@/components/shared/ConfigRestoreSection.vue'
import GameBindingFields from '@/components/blocks/internal/GameBindingFields.vue'
import { usePluginRegistry } from '@/composables/usePluginScriptTypes'
import { indexPluginScriptTypes } from '@/utils/pluginScriptTypes'
import { SCRIPT_METADATA } from '@/utils/scriptMetadata'
import {
  resolveScriptEditorAccountReturn,
  scriptEditorAccountReturnState,
  useScriptEditorNavigation,
  useScriptEditorReturn,
} from '@/router/scriptEditorRoutes'
import type { PluginUiActivation } from '@/utils/pluginUiRequests'
import ConfigBlockList from './ConfigBlockList.vue'
import {
  actionsDisabledKey,
  isPageAction,
  pageActionsKey,
} from '@/components/declarative/declarativeLayout'
import { createDeclarativeI18n } from '@/components/declarative/declarativeI18n'
import { useDeclarativeOptions } from '@/composables/useDeclarativeOptions'
import ConfigEditorHeader from './ConfigEditorHeader.vue'
import NativeGuiSessionModal from './NativeGuiSessionModal.vue'
import { supportsSharedConfig } from '@/composables/scriptConfig'
import { useDeclarativeConfigEditor, type ConfigEditorTarget } from './useDeclarativeConfigEditor'

const props = defineProps<
  ({ mode: 'script' | 'user'; planId?: never } | { mode: 'plan'; planId: string }) & {
    setup?: boolean
    subPage?: string
  }
>()
const { t, te, locale } = useI18n()
const route = useRoute()
const router = useRouter()
const openEditor = useScriptEditorNavigation()
const returnFromEditor = useScriptEditorReturn()
const scriptType = computed(() => String(route.params.scriptType))
const pluginRegistry = usePluginRegistry(computed(() => props.mode !== 'plan'))
const scriptPlugin = computed(() =>
  indexPluginScriptTypes(pluginRegistry.data.value?.data).byScriptKey.get(scriptType.value)
)
const scriptLogo = computed(() => scriptPlugin.value?.iconSrc ?? SCRIPT_METADATA.General.logo)
const headingTitle = computed(() => {
  const name = draft.values.info?.name
  if (typeof name === 'string' && name.trim()) return name.trim()
  return props.mode === 'user' ? t('core.comp.editUser') : t('core.comp.editScript')
})
const scriptId = computed(() => String(route.params.scriptId ?? ''))
const userId = computed(() => String(route.params.userId ?? ''))
const setupMode = computed(() => props.mode === 'script' && props.setup === true)
const target = computed<ConfigEditorTarget>(() => {
  if (props.mode === 'plan') {
    const day = route.query.planId === props.planId ? route.query.day : undefined
    return { mode: 'plan', id: props.planId, ...(typeof day === 'string' && { day }) }
  }
  if (props.mode === 'user') return { mode: 'user', scriptId: scriptId.value, id: userId.value }
  return { mode: setupMode.value ? 'setup' : 'script', id: scriptId.value }
})
const editor = useDeclarativeConfigEditor(
  target,
  computed(() => supportsSharedConfig(scriptPlugin.value))
)
const {
  draft,
  ui,
  context,
  hasWebhooks,
  configUid,
  groups,
  surface,
  wheel,
  resolveSubPageMount,
  wheelTarget,
  refreshWheel,
  wheelEditor,
  tables,
  saving,
  canSave,
  canSubmit,
  optionsInvalid,
  creatingUser,
  finishSetup,
  backupTargets,
  restoreApi,
  onRestored,
  native,
  nativeStopError,
  nativeActions,
  startNative,
  stopNative,
  busy,
  formBusy,
  loading,
  error,
  activeFields,
  runningKey,
  runAction,
  beforeLeave,
  commitField,
  reload,
  save,
} = editor
// 自定义页面可能只渲染 info，触发器仍按整个编辑器的可见字段解析。
const pageGroups = computed(() =>
  groups.value.map(({ name, hints }) => [name, hints.filter(isPageAction)] as const)
)
const { optionsFor } = useDeclarativeOptions(
  computed(() => ({
    ...draft.values,
    uid: configUid.value,
    pluginName: context.value?.pluginName,
    ui: { hints: Object.fromEntries(pageGroups.value) },
  }))
)
// 原生表单和插件内的声明式分组共用动作状态，保存时仍可编辑普通字段。
provide(actionsDisabledKey, busy)
provide(
  pageActionsKey,
  computed(() => {
    const i18n = createDeclarativeI18n(
      t,
      te,
      locale.value,
      context.value?.i18nNamespace ?? '',
      props.mode
    )
    return pageGroups.value.flatMap(([group, hints]) =>
      hints.map(hint => {
        const key = group + '.' + hint.field
        return {
          key,
          position: hint.action_ref,
          control: {
            component: hint.component,
            label: i18n.config(key + '.label') ?? hint.description ?? hint.field,
            options: optionsFor(group, hint).map(option => ({
              ...option,
              label: i18n.config(key + '.options.' + option.value) ?? option.label,
            })),
            disabled: busy.value || hint.editable !== true,
            loading: activeFields.value.includes(key) || runningKey.value === key,
          },
          run: (value: unknown) => runAction(group, hint, value),
        }
      })
    )
  })
)
const nativeSessionMode = computed<'config' | 'view' | null>(() => {
  if (native.showViewMask.value) return 'view'
  if (native.showConfigMask.value) return 'config'
  return null
})
const nativeSessionSubtitle = computed(() => {
  const title = headingTitle.value.trim()
  const type = scriptType.value.trim()
  if (!title || title === type) return type || undefined
  return type ? `${type} · ${title}` : title
})
const [DefineForm, EditorForm] = createReusableTemplate<{ locked: boolean }>()
const [DefineFallback, EditorFallback] = createReusableTemplate<{ locked: boolean }>()
const [DefineRestore, RestoreModal] = createReusableTemplate<{
  locked: boolean
  embedded?: boolean
}>()
const restoreGroup = ref<HTMLElement | null>(null)
const restoreOpen = ref(false)
watch([configUid, userId, scriptId, () => props.subPage], () => {
  restoreOpen.value = false
})
function finish(activation?: PluginUiActivation) {
  if (!setupMode.value) return save()
  return finishSetup(
    id => openEditor(scriptType.value, 'user', { scriptId: scriptId.value, userId: id }),
    activation
  )
}

const subPageId = computed(() => props.subPage?.trim() || '')
const subPageWheel = computed(() =>
  subPageId.value ? resolveSubPageMount(subPageId.value) : undefined
)
const accountReturnTarget = () => resolveScriptEditorAccountReturn(router, scriptId.value)
function currentAccountReturnState() {
  const account = accountReturnTarget()
  return account && scriptEditorAccountReturnState(account)
}
function openScriptSettings() {
  const state =
    props.mode === 'user'
      ? scriptEditorAccountReturnState({
          scriptId: scriptId.value,
          scriptType: scriptType.value,
          userId: userId.value,
        })
      : currentAccountReturnState()
  openEditor(scriptType.value, 'script', { id: scriptId.value }, state)
}
function handleCancel() {
  returnFromEditor(props.mode === 'script' ? scriptId.value : undefined)
}
function openSubPage(pageId: string, query?: Record<string, string>) {
  if (props.mode === 'user') {
    void router.push({
      name: 'GenericUserSubPage',
      params: {
        scriptId: scriptId.value,
        userId: userId.value,
        scriptType: scriptType.value,
        pageId,
      },
      query,
    })
  } else if (props.mode === 'script') {
    void router.push({
      name: 'GenericScriptSubPage',
      params: { scriptId: scriptId.value, scriptType: scriptType.value, pageId },
      query,
      state: currentAccountReturnState(),
    })
  }
}
function backFromSubPage() {
  if (props.mode === 'user') {
    openEditor(scriptType.value, 'user', { scriptId: scriptId.value, userId: userId.value })
  } else if (props.mode === 'script') {
    openScriptSettings()
  } else {
    void router.push({ name: 'Scripts' })
  }
}
function makePanelEditor(locked: boolean, resolveMount = () => wheel.value) {
  return wheelEditor(locked, resolveMount, undefined, {
    scriptName: headingTitle.value,
    scriptType: scriptType.value,
    hasBackupTargets: backupTargets.value.length > 0,
    nativeSessionActive: Boolean(native.taskId.value),
    nativeSessionLoading: native.configLoading.value,
    openPage: openSubPage,
    back: backFromSubPage,
    openScriptSettings,
    startNativeSession: async (operation = 'config') => {
      if (!locked) await startNative(operation)
    },
    openRestoreModal: async () => {
      restoreOpen.value = true
      if (!subPageId.value) {
        await nextTick()
        restoreGroup.value?.scrollIntoView({ behavior: 'smooth', block: 'start' })
      }
    },
  })
}

if (props.mode !== 'plan') {
  onBeforeRouteLeave(beforeLeave)
  onBeforeRouteUpdate(
    (to, from) =>
      (to.params.scriptId === from.params.scriptId &&
        to.params.userId === from.params.userId &&
        to.params.pageId === from.params.pageId) ||
      beforeLeave()
  )
}
defineExpose({ beforeLeave })
</script>

<template>
  <DefineFallback v-slot="{ locked }">
    <a-alert
      v-if="surface"
      class="panel-fallback-notice"
      type="info"
      show-icon
      :message="t('bootstrap.apiErrors.pluginPanelFallback', '插件界面不可用，已切换到预设界面。')"
    />
    <slot name="fallback">
      <DeclarativeForm
        v-if="groups.length || setupMode"
        :user-info-preset="mode === 'user'"
        :groups="groups"
        :tables="tables"
        :steps="ui?.steps ?? []"
        :sections="ui?.sections ?? {}"
        :plugin-name="context?.pluginName"
        :setup-mode="setupMode"
        :submit-disabled="setupMode ? !canSubmit : !canSave"
        :submitting="saving || creatingUser"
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
        @update:options-invalid="optionsInvalid = $event"
        @action="runAction"
        @finish="finish()"
      >
        <template v-if="mode !== 'plan'" #group-game>
          <GameBindingFields
            variant="section"
            :script-id="scriptId"
            :namespace="context?.i18nNamespace ?? undefined"
          />
        </template>
      </DeclarativeForm>
    </slot>
  </DefineFallback>
  <DefineForm v-slot="{ locked }">
    <StateView
      :loading="loading"
      :error="error"
      :empty="
        !configUid ||
        (context?.blocks == null &&
          !surface &&
          !$slots.fallback &&
          !groups.length &&
          !setupMode &&
          !hasWebhooks &&
          !backupTargets.length &&
          !nativeActions.length)
      "
      :empty-description="t('core.plugins.noConfigFields')"
      overlay-loading
      @retry="reload"
    >
      <ConfigBlockList
        v-if="context?.blocks != null"
        :editor="editor"
        :mode="mode"
        :script-id="scriptId"
        :user-id="userId"
        :locked="locked"
        :setup-mode="setupMode"
        @finish="finish()"
      />
      <PluginUiMount
        v-else-if="wheel"
        :mount="wheel"
        :target="wheelTarget"
        :editor="makePanelEditor(locked)"
        :refresh="refreshWheel"
      >
        <template #fallback><EditorFallback :locked="locked" /></template>
        <a-button
          v-if="setupMode"
          type="primary"
          :disabled="locked || !canSubmit"
          :loading="saving || creatingUser"
          @click="finish(wheel)"
        >
          {{ t('core.taskboard.complete') }}
        </a-button>
      </PluginUiMount>
      <EditorFallback v-else :locked="locked" />
    </StateView>
  </DefineForm>
  <DefineRestore v-slot="{ locked, embedded }">
    <ConfigRestoreSection
      v-if="backupTargets.length"
      v-model:open="restoreOpen"
      :embedded="embedded"
      :targets="backupTargets"
      :api="restoreApi"
      :on-restored="onRestored"
      :on-native-view="nativeActions.includes('view') ? () => startNative('view') : undefined"
      :dirty="draft.dirtyCount.value > 0"
      :disabled="locked || busy || loading"
      :script-name="scriptType"
      :script-id="scriptId"
      :user-id="mode === 'user' ? userId : null"
    />
  </DefineRestore>
  <EditorForm v-if="mode === 'plan'" :locked="context?.locked ?? false" />
  <ConfigEditShell v-else-if="subPageId" :surface="false">
    <ConfigLockPanel
      v-slot="{ locked }"
      :script-id="scriptId"
      :user-id="mode === 'user' ? userId : undefined"
      content-class="config-editor-subpage"
      :disabled="formBusy"
    >
      <RestoreModal :locked="locked || !!context?.locked" />
      <StateView
        :loading="loading"
        :error="error"
        :empty="!configUid"
        :empty-description="t('core.plugins.noConfigFields')"
        overlay-loading
        @retry="reload"
      >
        <PluginUiMount
          v-if="subPageWheel"
          :mount="subPageWheel"
          :target="wheelTarget"
          :editor="makePanelEditor(locked || !!context?.locked, () => subPageWheel)"
          :refresh="() => refreshWheel(() => subPageWheel)"
        >
          <template #fallback>
            <a-alert
              type="warning"
              show-icon
              :message="t('bootstrap.apiErrors.pluginPanelUnavailable', '插件界面不可用。')"
            >
              <template #action>
                <a-button size="small" @click="backFromSubPage">{{
                  t('core.plugins.back')
                }}</a-button>
              </template>
            </a-alert>
          </template>
        </PluginUiMount>
        <a-result v-else status="warning" :title="t('bootstrap.apiErrors.pluginPanelUnavailable')">
          <template #extra>
            <a-button type="primary" @click="backFromSubPage">{{
              t('core.plugins.back')
            }}</a-button>
          </template>
        </a-result>
      </StateView>
    </ConfigLockPanel>
    <template #overlay>
      <NativeGuiSessionModal
        :mode="nativeSessionMode"
        :stopping="native.stopping.value"
        :subtitle="nativeSessionSubtitle"
        :error="nativeStopError"
        @finish="stopNative"
      />
    </template>
  </ConfigEditShell>
  <ConfigEditShell v-else :surface="true">
    <template #header>
      <ConfigEditorHeader
        :editor="editor"
        :mode="mode"
        :script-id="scriptId"
        :user-id="userId"
        :title="headingTitle"
        :script-type="scriptPlugin?.displayName ?? scriptType"
        :logo-src="scriptLogo"
        @back="handleCancel"
      />
    </template>
    <ConfigLockPanel
      v-slot="{ locked }"
      :script-id="scriptId"
      :user-id="mode === 'user' ? userId : undefined"
      content-class="config-editor-content"
      game-binding="none"
      :disabled="formBusy"
    >
      <EditorForm :locked="locked || !!context?.locked" />
      <WebhookManager
        v-if="context?.blocks == null && hasWebhooks"
        :key="userId"
        mode="user"
        :script-id="scriptId"
        :user-id="userId"
      />
      <div v-if="backupTargets.length" ref="restoreGroup">
        <RestoreModal :locked="locked || !!context?.locked" :embedded="true" />
      </div>
    </ConfigLockPanel>
    <template #overlay>
      <NativeGuiSessionModal
        :mode="nativeSessionMode"
        :stopping="native.stopping.value"
        :subtitle="nativeSessionSubtitle"
        :error="nativeStopError"
        @finish="stopNative"
      />
    </template>
  </ConfigEditShell>
</template>

<style scoped>
.config-editor-content {
  padding-inline: 8px;
}

.panel-fallback-notice {
  margin-bottom: 8px;
}
@media (max-width: 768px) {
  .config-editor-content {
    padding-inline: 0;
  }
}
</style>
