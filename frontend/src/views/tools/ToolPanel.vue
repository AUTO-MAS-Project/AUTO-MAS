<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { createReusableTemplate } from '@vueuse/core'
import { message } from 'ant-design-vue'
import type { ToolEntry_ui } from '@/api'
import { DeclarativeForm } from '@/components/declarative'
import {
  declarativeGroups,
  declarativeTables,
  declarativeValues,
  resolveActionOwner,
  visibleGroups,
} from '@/components/declarative/declarativeLayout'
import { StateView } from '@/components/ui'
import { useConfirm } from '@/composables/useConfirm'
import { useDeclarativeActions } from '@/composables/useDeclarativeActions'
import { usePluginSettingsDraft, type SettingsChange } from '@/composables/usePluginSettingsDraft'
import { useSaveQueue } from '@/composables/useSaveQueue'
import { useToolConfig } from '@/composables/useToolConfig'
import PluginUiMount from '@/host/PluginUiMount.vue'
import type { PluginUiEditor, WheelMount } from '@/host/usePluginUiRuntime'
import { requestApi, apiErrorMessage } from '@/utils/apiResult'
import { compatibleWheel } from '@/utils/pluginScriptTypes'
import { beginAnalyticsOperation } from '@/utils/analytics'
import SettingsDirtyBar from '../pluginCenter/settings/SettingsDirtyBar.vue'

const props = defineProps<{
  pluginId: string
  configUid: string
  legacy?: WheelMount
  refresh: () => Promise<boolean>
}>()
const { t, locale } = useI18n()
const { confirm } = useConfirm()
const [DefineForm, ToolForm] = createReusableTemplate()
// 父组件以配置 UID 为 key，延迟提交始终针对原工具。
const { query, write } = useToolConfig(props.configUid)
const queue = useSaveQueue()
const draft = usePluginSettingsDraft()
const revision = ref(0)
const invalid = ref(false)
const saving = ref(false)
const context = computed(() => query.data.value?.editor)
const ui = computed<ToolEntry_ui | undefined>(() => query.data.value?.data.ui)
const locked = computed(() => !context.value || !!context.value.locked)
const groups = computed(() => visibleGroups(declarativeGroups(ui.value), draft.values))
const mount = computed(
  () => props.legacy ?? compatibleWheel(context.value?.frontendSurfaces?.tools)
)
const { activeFields, runningKey, runAction } = useDeclarativeActions(
  computed(() => props.configUid),
  saving,
  () => query.refetch(),
  () => ui.value?.hints,
  write,
  draft
)
watch(
  query.data,
  data => {
    if (!data) return
    draft.reset(declarativeValues(declarativeGroups(ui.value), data.data), {
      keepDraft: revision.value > 0,
    })
    revision.value++
  },
  { immediate: true }
)

async function refreshPanel() {
  if (!(await props.refresh())) return false
  if (props.legacy) return true
  const result = await query.refetch()
  return result.isSuccess && !!mount.value
}
async function canLeave() {
  if (saving.value || queue.isSaving.value) return false
  if (!draft.dirtyCount.value) return true
  return confirm({
    title: t('core.edit.youHaveUnsavedChanges'),
    okText: t('core.edit.discardChanges'),
    cancelText: t('core.edit.keepEditing'),
    tone: 'warning',
  })
}
defineExpose({ canLeave })

async function save(
  fields: SettingsChange[],
  submitted = draft.snapshot(fields),
  activation?: WheelMount
) {
  if (locked.value || saving.value || invalid.value) return false
  saving.value = true
  try {
    await requestApi(() => write(submitted, activation), t('core.plugins.saveFailed'))
    draft.commit(submitted, fields)
    await query.refetch()
    return true
  } catch (error) {
    draft.saveFailed(error, fields)
    message.error(apiErrorMessage(error, t('core.plugins.saveFailed')))
    return false
  } finally {
    saving.value = false
  }
}
function saveForm() {
  const fields = draft.changes.value
  if (!fields.length) return
  const submitted = draft.snapshot(fields)
  void queue.enqueue(() => save(fields, submitted))
}

const editor = computed<PluginUiEditor>(() => ({
  locale: locale.value,
  locked: locked.value,
  busy: saving.value || !!runningKey.value,
  groups: groups.value,
  values: draft.values,
  configRevision: revision.value,
  fieldErrors: draft.errors.value,
  enqueueCommit: queue.enqueue,
  async save(changes, commit) {
    const activation = mount.value
    if (!activation || locked.value)
      return { ok: false, code: 'read_only', message: t('core.plugins.saveFailed') }
    for (const { group, field, value } of changes) draft.update(group, field, value)
    if (!commit || !changes.length) return { ok: true }
    const before = revision.value
    if (await save(changes, draft.snapshot(changes), activation)) {
      return revision.value === before + 1
        ? { ok: true, readbackRevision: revision.value }
        : { ok: true }
    }
    return {
      ok: false,
      code: 'save_failed',
      message: t('core.plugins.saveFailed'),
      fieldErrors: draft.errors.value,
    }
  },
  runAction: (group, hint, canRun) =>
    runAction(group, hint, resolveActionOwner(groups.value, group, hint.field!), {
      activation: mount.value!,
      canRun,
    }),
  notify: (severity, text) => void message[severity](text),
}))

// 自定义面板由 PluginUiMount 记录，自动表单只在首次成功读取时记录一次。
watch(
  query.data,
  data => {
    if (data && !mount.value)
      beginAnalyticsOperation('tool_panel_opened').finish({ outcome: 'success' })
  },
  { immediate: !!query.data.value, once: true }
)
</script>

<template>
  <StateView
    :loading="!legacy && query.isPending.value"
    :empty="!legacy && !query.data.value"
    :error="query.error.value?.message"
    @retry="query.refetch()"
  >
    <DefineForm>
      <DeclarativeForm
        v-if="groups.length"
        :groups="groups"
        :tables="declarativeTables(ui)"
        :steps="ui?.steps ?? []"
        :sections="ui?.sections ?? {}"
        :plugin-name="context?.pluginName"
        :uid="configUid"
        :namespace="context?.i18nNamespace ?? ''"
        scope="tools"
        :values="draft.values"
        :errors="draft.errors.value"
        :disabled="locked || saving || !!runningKey"
        :active-fields="activeFields"
        :running-key="runningKey"
        :submitting="saving"
        :submit-disabled="!draft.dirtyCount.value"
        @update:value="draft.update"
        @update:options-invalid="invalid = $event"
        @action="runAction"
        @finish="saveForm"
      >
        <template #footer="{ wizard }">
          <SettingsDirtyBar
            v-if="draft.dirtyCount.value"
            :count="draft.dirtyCount.value"
            :saving="saving"
            :disabled="locked || !!runningKey"
            :save-disabled="invalid"
            :wizard="wizard"
            @discard="draft.discard"
            @save="saveForm"
          />
        </template>
      </DeclarativeForm>
      <NoData
        v-else
        :description="t(mount ? 'core.plugins.loadFailed' : 'core.plugins.noSettings')"
      />
    </DefineForm>
    <PluginUiMount
      v-if="mount"
      :mount="mount"
      :editor="editor"
      :refresh="refreshPanel"
      :target="{
        kind: 'tools',
        pluginId,
        configUid: configUid || pluginId,
        scriptId: null,
        userId: null,
        planId: null,
      }"
    >
      <template #fallback><ToolForm /></template>
    </PluginUiMount>
    <ToolForm v-else />
  </StateView>
</template>
