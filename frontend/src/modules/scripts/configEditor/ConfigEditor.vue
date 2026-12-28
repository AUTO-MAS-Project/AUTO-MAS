<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, provide, ref, watch } from 'vue'
import { createReusableTemplate } from '@vueuse/core'
import { useI18n } from 'vue-i18n'
import { type RouteLocationNormalized, useRoute, useRouter } from 'vue-router'
import { routeViewKey, useEditorNavigation } from '@/core/navigation/editorNavigation'
import { ConfigEditShell, StateView } from '@/shared/ui'
import { DeclarativeForm } from '@/plugin-panel/declarative'
import ConfigLockPanel from '@/modules/scripts/components/ConfigLockPanel.vue'
import PluginUiMount from '@/plugin-panel/runtime/PluginUiMount.vue'
import WebhookManager from '@/plugin-panel/widgets/WebhookManager.vue'
import ConfigRestoreSection from '@/core/ui/ConfigRestoreSection.vue'
import GameBindingFields from '@/plugin-panel/widgets/GameBindingFields.vue'
import { gameBindingDraftKey } from '@/core/games/useGameBinding'
import { configRestoreContextKey } from '@/plugin-panel/blocks/configRestoreContext'
import { commitAccountFieldKey } from '@/plugin-panel/widgets/saveBlockField'
import { usePluginRegistry } from '@/core/plugins/usePluginScriptTypes'
import { indexPluginScriptTypes } from '@/core/plugins/pluginScriptTypes'
import { SCRIPT_METADATA } from '@/core/scripts/scriptMetadata'
import {
  resolveScriptEditorAccountReturn,
  scriptEditorAccountReturnState,
  useScriptEditorNavigation,
  useScriptEditorReturn,
} from '@/modules/scripts/scriptEditorRoutes'
import type { PluginUiActivation } from '@/core/plugins/pluginUiRequests'
import { isPageAction, pageActionsKey } from '@/plugin-panel/declarative/declarativeLayout'
import { createDeclarativeI18n } from '@/plugin-panel/declarative/declarativeI18n'
import ConfigEditorHeader from './ConfigEditorHeader.vue'
import ConfigSaveStatus from './ConfigSaveStatus.vue'
import NativeGuiSessionModal from '@/modules/scripts/components/NativeGuiSessionModal.vue'
import { supportsSharedConfig } from '@/core/config/scriptConfig'
import { useDeclarativeConfigEditor, type ConfigEditorTarget } from './useDeclarativeConfigEditor'

const props = defineProps<
  ({ mode: 'script' | 'user'; planId?: never } | { mode: 'plan'; planId: string }) & {
    setup?: boolean
    subPage?: string
    saveTarget?: HTMLElement | null
  }
>()
const emit = defineEmits<{ planMissing: [planId: string] }>()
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
  computed(() => supportsSharedConfig(scriptPlugin.value)),
  planId => emit('planMissing', planId)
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
  saveError,
  saveControlsDisabled: disabled,
  exclusive,
  canSave,
  canSubmit,
  optionsInvalid,
  creatingUser,
  finishSetup,
  backupTargets,
  restoreApi,
  native,
  nativeStopError,
  nativeActions,
  startNative,
  stopNative,
  busy,
  loading,
  error,
  activeFields,
  runningKey,
  runAction,
  beforeLeave,
  beforePageChange,
  reload,
  save,
} = editor
if (props.mode !== 'plan') provide(gameBindingDraftKey, editor.gameBinding)
if (props.mode === 'user') provide(commitAccountFieldKey, editor.commitAccountField)
// 自定义页面可能只渲染 info，触发器仍按整个编辑器的可见字段解析。
const pageGroups = computed(() =>
  groups.value.map(({ name, hints }) => [name, hints.filter(isPageAction)] as const)
)
const configI18n = computed(() =>
  createDeclarativeI18n(t, te, locale.value, context.value?.i18nNamespace ?? '', props.mode)
)
// 自定义面板可能没有渲染出错的分区，保存栏也需要展示字段说明和错误。
const panelErrors = computed(() => {
  const errors = draft.errors.value
  const keys = new Set([...draft.review, ...Object.keys(errors)])
  return [...keys].map(key => {
    const [group = '', field = ''] = key.split('.')
    const hint = ui.value?.hints?.[group]?.find(item => item.field === field)
    const label =
      configI18n.value.config(key + '.label') ||
      hint?.description ||
      configI18n.value.config(group + '.label') ||
      field
    return { key, label, group, field, error: errors[key] }
  })
})
provide(
  pageActionsKey,
  computed(() => {
    const i18n = configI18n.value
    return pageGroups.value.flatMap(([group, hints]) =>
      hints.map(hint => {
        const key = group + '.' + hint.field
        return {
          key,
          position: hint.action_ref,
          control: {
            component: hint.component,
            label: i18n.config(key + '.label') ?? hint.description ?? hint.field,
            disabled: hint.editable !== true,
            loading: activeFields.value.includes(key) || runningKey.value === key,
          },
          run: () => runAction(group, hint),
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
const [DefineSave, SaveStatus] = createReusableTemplate()
const [DefineErrors, SaveErrors] = createReusableTemplate()
const [DefineForm, EditorForm] = createReusableTemplate<{ locked: boolean }>()
const [DefineFallback, EditorFallback] = createReusableTemplate<{ locked: boolean }>()
const [DefineRestore, RestoreModal] = createReusableTemplate<{
  locked: boolean
  embedded?: boolean
}>()
const restoreGroup = ref<HTMLElement | null>(null)
const restoreOpen = ref(false)
const pluginFallback = ref(false)
watch([wheel, configUid], () => {
  pluginFallback.value = false
})
const layoutUses = (name: string) =>
  !pluginFallback.value && Boolean(wheel.value?.layout?.some(node => node.use === name))
const restoreDisabled = computed(
  () => !!context.value?.locked || busy.value || loading.value || saving.value
)
const restoreOnNativeView = computed(() =>
  nativeActions.value.includes('view') ? () => startNative('view') : undefined
)
provide(configRestoreContextKey, {
  targets: backupTargets,
  api: restoreApi,
  open: restoreOpen,
  onNativeView: restoreOnNativeView,
  dirty: computed(() => draft.dirtyCount.value > 0),
  disabled: restoreDisabled,
  scriptName: scriptType,
  scriptId,
  userId: computed(() => (props.mode === 'user' ? userId.value : null)),
})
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
        const targetEl = restoreGroup.value ?? document.querySelector('.config-restore-group')
        targetEl?.scrollIntoView({ behavior: 'smooth', block: 'start' })
      }
    },
  })
}

// 立即拦截交互，超过 200 ms 才改变外观。inert 会移走焦点，解除后回到原控件。
const showSaving = ref(false)
const failed = computed(
  () => !!draft.dirtyCount.value && (!!saveError.value || !!panelErrors.value.length)
)
// 显式提交不闪出未保存提示，已确认写入的字段则立即从计数中移除。
const displayedDirtyCount = computed<number>(previous => {
  const count = draft.dirtyCount.value
  return exclusive.value ? Math.min(previous ?? 0, count) : count
})
watch(exclusive, (locked, _, onCleanup) => {
  if (!locked) return
  const focus = typeof document !== 'undefined' ? document.activeElement : null
  const timer = setTimeout(() => {
    showSaving.value = true
  }, 200)
  onCleanup(() => {
    clearTimeout(timer)
    showSaving.value = false
    if (focus && typeof HTMLElement !== 'undefined' && focus instanceof HTMLElement) {
      void nextTick(() => {
        if (focus.isConnected && document.activeElement === document.body)
          focus.focus({ preventScroll: true })
      })
    }
  })
})

function onSaveShortcut(event: KeyboardEvent) {
  if (
    event.defaultPrevented ||
    event.isComposing ||
    !(event.ctrlKey || event.metaKey) ||
    event.key.toLowerCase() !== 's'
  )
    return
  event.preventDefault()
  if (!event.repeat) void save()
}
onMounted(() => window.addEventListener('keydown', onSaveShortcut))
onUnmounted(() => window.removeEventListener('keydown', onSaveShortcut))

const canNavigate = useEditorNavigation(router, () => editor.invalidations)
if (props.mode !== 'plan') {
  // 等目标页的插件能力检查完成再保存，避免漏掉等待期间的输入。
  const removeGuard = router.beforeResolve((to, from) => {
    if (!canNavigate(to)) return false
    if (!to.meta.viewKey || routeViewKey(to) !== routeViewKey(from)) return beforeLeave()
    return to.params.pageId === from.params.pageId || beforePageChange()
  })
  onUnmounted(removeGuard)
}
defineExpose({
  beforeLeave: (to?: RouteLocationNormalized) => (!to || canNavigate(to)) && beforeLeave(),
})
</script>

<template>
  <DefineSave>
    <ConfigSaveStatus
      v-if="configUid || displayedDirtyCount || showSaving"
      :count="displayedDirtyCount"
      :saving="showSaving"
      :failed="failed"
      :disabled="disabled"
      :can-save="canSave"
      @discard="draft.discard"
      @save="save()"
    />
  </DefineSave>
  <DefineErrors>
    <div v-if="failed" class="save-errors" role="alert">
      <div class="save-reason">
        <strong>{{ saveError || t('core.plugins.saveFailed') }}</strong>
        <ul v-if="panelErrors.length" class="panel-errors">
          <li v-for="{ key, label, group, field, error } in panelErrors" :key="key">
            <strong v-if="label">{{ label }}</strong>
            <template v-if="draft.review.has(key)">
              {{ t('core.plugins.reviewSavedField') }}
              <a-button size="small" :disabled="disabled" @click="draft.discardField(group, field)">
                {{ t('core.plugins.useSavedValue') }}
              </a-button>
              <a-button size="small" :disabled="disabled" @click="draft.review.delete(key)">
                {{ t('core.plugins.keepDraftValue') }}
              </a-button>
            </template>
            <template v-else>{{ error }}</template>
          </li>
        </ul>
      </div>
      <a-button danger :disabled="disabled" @click="draft.discard">{{
        t('core.edit.discardChanges')
      }}</a-button>
      <a-button type="primary" :disabled="disabled || !canSave" @click="save()">{{
        t('core.common.retry')
      }}</a-button>
    </div>
  </DefineErrors>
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
        :disabled="locked || busy || loading"
        :active-fields="activeFields"
        :running-key="runningKey"
        @update:value="draft.update"
        @commit="editor.commitAccountField"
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
        (!surface &&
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
      <PluginUiMount
        v-if="wheel"
        :mount="wheel"
        :target="wheelTarget"
        :editor="makePanelEditor(locked)"
        :refresh="refreshWheel"
        @fallback="pluginFallback = $event"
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
      :on-native-view="nativeActions.includes('view') ? () => startNative('view') : undefined"
      :dirty="draft.dirtyCount.value > 0"
      :disabled="locked || busy || loading || saving"
      :script-name="scriptType"
      :script-id="scriptId"
      :user-id="mode === 'user' ? userId : null"
    />
  </DefineRestore>
  <template v-if="mode === 'plan'">
    <Teleport v-if="saveTarget" :to="saveTarget"><SaveStatus /></Teleport>
    <SaveStatus v-else />
    <SaveErrors />
    <div :inert="exclusive" :aria-busy="exclusive">
      <EditorForm :locked="context?.locked ?? false" />
    </div>
  </template>
  <ConfigEditShell v-else-if="subPageId" class="editor-with-header" :surface="false">
    <template #header>
      <div class="subpage-status"><SaveStatus /></div>
      <SaveErrors />
    </template>
    <ConfigLockPanel
      v-slot="{ locked }"
      :script-id="scriptId"
      :user-id="mode === 'user' ? userId : undefined"
      content-class="config-editor-subpage"
      :disabled="busy"
      :saving="exclusive"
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
  <ConfigEditShell v-else class="editor-with-header">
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
      >
        <SaveStatus />
      </ConfigEditorHeader>
      <SaveErrors />
    </template>
    <ConfigLockPanel
      v-slot="{ locked }"
      :script-id="scriptId"
      :user-id="mode === 'user' ? userId : undefined"
      content-class="config-editor-content"
      game-binding="none"
      :disabled="busy"
      :saving="exclusive"
    >
      <EditorForm :locked="locked || !!context?.locked" />
      <WebhookManager
        v-if="hasWebhooks && !layoutUses('webhooks')"
        :key="userId"
        mode="user"
        :script-id="scriptId"
        :user-id="userId"
      />
      <div
        v-if="backupTargets.length && !layoutUses('config-restore')"
        ref="restoreGroup"
      >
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
/* 页头和错误提示按实际高度排布，只有表单滚动。 */
.editor-with-header {
  height: 100%;
}
.editor-with-header :deep(.config-edit-shell__surface),
.editor-with-header :deep(.config-edit-shell__body) {
  overflow: auto;
}
/* 子页标题由插件绘制，保存入口放在宿主页头，避免遮挡插件工具栏。 */
.subpage-status {
  margin-block: -12px 12px;
}
.save-errors {
  position: sticky;
  top: var(--plan-editor-header-height, 0px);
  z-index: 2;
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  align-items: center;
  margin-bottom: 16px;
  padding: 10px 14px;
  border: 1px solid var(--ant-color-error-border);
  border-radius: var(--ant-border-radius-lg);
  background: var(--ant-color-error-bg);
  color: color-mix(in srgb, var(--ant-color-error) 65%, var(--ant-color-text));
  font-size: 14px;
  line-height: 1.55;
}
.save-reason {
  flex: 1 1 220px;
  overflow-wrap: anywhere;
  display: flex;
  align-items: baseline;
  gap: 8px;
  flex-wrap: wrap;
}

.config-editor-content {
  padding-inline: 8px;
}

.panel-errors {
  max-height: 25vh;
  overflow: auto;
  margin: 0;
  padding: 0;
  list-style: none;
  overflow-wrap: anywhere;
  color: inherit;
}

.panel-errors li {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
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
