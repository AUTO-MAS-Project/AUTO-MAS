<template>
  <section
    v-if="row"
    class="config-section app-page-section"
    :class="{ 'config-section--collapsed': !expanded }"
  >
    <header class="config-header" @click="toggleExpanded">
      <div
        class="config-header-title"
        role="button"
        tabindex="0"
        :aria-expanded="expanded"
        @keydown.enter.prevent="toggleExpanded"
        @keydown.space.prevent="toggleExpanded"
      >
        <span class="collapse-chevron" aria-hidden="true">
          <DownOutlined v-if="expanded" />
          <RightOutlined v-else />
        </span>
        <h3>{{ title }}</h3>
        <span v-if="configSummary" class="config-summary">{{ configSummary }}</span>
      </div>
      <a-space v-if="locked || dirty" wrap @click.stop>
        <StatusChip v-if="locked" tone="processing">{{ t('core.games.inUse') }}</StatusChip>
        <a-button v-if="dirty" :disabled="saving" @click="resetDraft">
          {{ t('core.emulator.cancel') }}
        </a-button>
        <a-button
          v-if="dirty"
          type="primary"
          :disabled="saveBlocked || optionsInvalid"
          :loading="saving"
          @click="save"
        >
          {{ t('core.emulator2.save') }}
        </a-button>
      </a-space>
    </header>

    <div v-if="expanded" class="config-form-body">
      <DeclarativeForm
        v-bind="form"
        @action="(group, hint) => group === 'action' && emit('action', hint)"
        @update:value="changeField"
        @update:options-invalid="optionsInvalid = $event"
      />
    </div>
  </section>

  <AppModal
    v-else
    :open="open"
    size="lg"
    :title="t('core.games.add')"
    :submitting="saving"
    :ok-disabled="!adapter?.hints?.length || optionsInvalid"
    :dirty="dirty"
    :dirty-title="t('core.games.discard')"
    dirty-description=""
    :mask-closable="false"
    @ok="save"
    @cancel="closeCreate"
  >
    <div class="plugin-form config-adapter">
      <FieldLabelWithHint :text="t('core.games.adapter')" variant="form" />
      <a-select
        v-model:value="selectedType"
        :options="types.map(item => ({ value: item.type, label: item.name }))"
        :aria-label="t('core.games.adapter')"
        :disabled="saving"
        size="large"
      />
    </div>
    <DeclarativeForm
      v-if="adapter"
      :key="adapter.type"
      class="create-game-fields"
      v-bind="form"
      @update:value="changeField"
      @update:options-invalid="optionsInvalid = $event"
    >
      <template v-if="pathAdapter" #field-action-info-path>
        <a-button :disabled="saving" :loading="searchingPath" @click="findPaths">
          {{ t('core.games.autoFindPath') }}
        </a-button>
      </template>
    </DeclarativeForm>
    <a-select
      v-if="pathOptions.length > 1"
      class="discovered-paths"
      :aria-label="t('core.games.selectDiscoveredPath')"
      :placeholder="t('core.games.selectDiscoveredPath')"
      :options="pathOptions.map(path => ({ value: path, label: path }))"
      :disabled="saving"
      @update:value="choosePath"
    />
  </AppModal>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { message } from 'ant-design-vue'
import { DownOutlined, RightOutlined } from '@ant-design/icons-vue'
import { AppModal, StatusChip } from '@/shared/ui'
import FieldLabelWithHint from '@/shared/ui/FieldLabelWithHint.vue'
import DeclarativeForm from '@/plugin-panel/declarative/DeclarativeForm.vue'
import { declarativeGroups, declarativeValues } from '@/plugin-panel/declarative/declarativeLayout'
import { createDeclarativeI18n } from '@/plugin-panel/declarative/declarativeI18n'
import { useGameConfigForm } from '../useGameConfigForm'
import type { ComponentHint, GameTypeItem } from '@/api'
import { gameActionHint, type GameRow } from '@/core/games/games'
import { useGamesApi } from '@/core/games/useGamesApi'
import { formatTargetConfigSummary } from '../gamePresentation'

const props = withDefaults(
  defineProps<{
    open: boolean
    row?: GameRow
    types: GameTypeItem[]
    group?: string
    actions?: ComponentHint[]
  }>(),
  { group: 'info', row: undefined, actions: undefined }
)
const emit = defineEmits<{
  action: [hint: ComponentHint]
  close: []
  created: [uid: string]
  dirtyChange: [uid: string, dirty: boolean]
}>()
const { t, te, locale } = useI18n()
const api = useGamesApi()
const selectedType = ref('')
const saving = ref(false)
const expanded = ref(false)
const adapter = computed(
  () => props.row?.type ?? props.types.find(item => item.type === selectedType.value)
)
const saveBlocked = computed(
  () => !!props.row && gameActionHint(props.row, props.row.uid, 'save')?.editable !== true
)
// 其他窗口的刷新也会临时阻止保存。保留本地输入焦点，字段自身的只读声明仍然生效。
const locked = computed(
  () =>
    saveBlocked.value &&
    !!props.row &&
    gameActionHint(props.row, props.row.uid, 'refresh')?.state !== 'busy'
)
const title = computed(() => {
  if (props.group === 'info') return t('core.edit.gameConfiguration')
  return (
    createDeclarativeI18n(
      t,
      te,
      locale.value,
      `plugins.${adapter.value?.pluginName}.config`,
      'game'
    ).config(`${props.group}.label`) ?? props.group
  )
})
const configSummary = computed(() => {
  const row = props.row
  if (!row || props.group !== 'info') return ''
  const namespace = `plugins.${row.type.pluginName}.config`
  const text = createDeclarativeI18n(t, te, locale.value, namespace, 'game')
  return formatTargetConfigSummary(row, t, text.config)
})

const values = computed(() =>
  declarativeValues(declarativeGroups(props.row?.document.ui), props.row?.document ?? {})
)
// 编辑使用实例的实时声明。只有新建才取插件模板，避免用默认值覆盖实例的隐藏字段。
const {
  form,
  dirty: edited,
  optionsInvalid,
  changeField,
  resetDraft,
  collectFields,
} = useGameConfigForm('game', props.group, () => ({
  uid: props.row?.uid ?? selectedType.value,
  pluginName: adapter.value?.pluginName,
  hints: props.row ? props.row.document.ui?.hints?.[props.group] : adapter.value?.hints,
  actions: props.actions,
  values: values.value,
  data: props.row ? values.value[props.group] : adapter.value?.defaults,
  disabled: locked.value || saving.value,
}))
const dirty = computed(
  () => edited.value || (!props.row && selectedType.value !== (props.types[0]?.type ?? ''))
)

const pathAdapter = computed(() => {
  const type = adapter.value?.type
  return props.open &&
    !props.row &&
    props.group === 'info' &&
    (type === 'mumu' || type === 'ldplayer' || type === 'avd')
    ? type
    : undefined
})
const searchingPath = ref(false)
const pathOptions = ref<string[]>([])
let pathLookup: AbortController | undefined

function clearPathLookup() {
  pathLookup?.abort()
  pathLookup = undefined
  searchingPath.value = false
  pathOptions.value = []
}

// UI 切到另一个适配器或手动改路径时，不允许较早的发现结果覆盖新输入。
watch([pathAdapter, () => form.value.values.info?.path, saving], clearPathLookup, { flush: 'sync' })

function closeCreate() {
  clearPathLookup()
  emit('close')
}

function choosePath(path: unknown) {
  if (
    !pathAdapter.value ||
    saving.value ||
    typeof path !== 'string' ||
    !pathOptions.value.includes(path)
  )
    return
  clearPathLookup()
  changeField('info', 'path', path)
}

async function findPaths() {
  const type = pathAdapter.value
  if (!type || saving.value || pathLookup) return
  const lookup = new AbortController()
  pathLookup = lookup
  searchingPath.value = true
  pathOptions.value = []
  try {
    const { data: paths = [] } = await api.searchPaths(type, lookup.signal)
    if (pathLookup !== lookup) return
    const [only] = paths
    if (paths.length === 1 && only) changeField('info', 'path', only)
    else if (paths.length > 1) pathOptions.value = paths
    else message.info(t('core.games.noPathFound'))
  } catch {
    if (pathLookup === lookup) message.error(t('core.games.pathDiscoveryFailed'))
  } finally {
    if (pathLookup === lookup) {
      pathLookup = undefined
      searchingPath.value = false
    }
  }
}

function toggleExpanded() {
  expanded.value = !expanded.value
}

// 同一目标回读只更新底稿，不重建表单。切换目标或新建时切换插件才丢弃旧草稿。
watch(
  [() => props.open, () => props.row?.uid],
  ([open]) => {
    if (open) {
      selectedType.value = props.types[0]?.type ?? ''
      expanded.value = false
      resetDraft()
    }
  },
  { immediate: true }
)
watch(selectedType, resetDraft)
watch(
  () => props.types,
  types => {
    if (!props.row && !adapter.value) selectedType.value = types[0]?.type ?? ''
  }
)
watch(
  dirty,
  value => {
    if (props.row) emit('dirtyChange', props.row.uid, value)
  },
  { immediate: true }
)
onBeforeUnmount(() => {
  clearPathLookup()
  if (props.row) emit('dirtyChange', props.row.uid, false)
})

async function save() {
  if (saveBlocked.value || saving.value || optionsInvalid.value || (props.row && !dirty.value))
    return
  const type = adapter.value
  const data = collectFields(!props.row)
  const fields = form.value.groups[0]?.hints
  const missingPath =
    props.group === 'info' &&
    fields?.some(
      hint =>
        hint.field === 'path' &&
        hint.editable &&
        hint.format !== 'optional' &&
        !form.value.values.info?.path
    )
  if (
    !type ||
    !fields?.length ||
    missingPath ||
    (props.group === 'info' && 'name' in data && !data.name)
  ) {
    message.warning(t('core.games.required'))
    return
  }
  saving.value = true
  try {
    if (props.row) {
      await api.update(props.row, { [props.group]: data })
      resetDraft()
    } else {
      const result = await api.create({ type: type.type, data: { info: data } })
      const uid = result.order?.[0]?.uid
      if (uid) emit('created', uid)
      closeCreate()
    }
  } catch (error) {
    message.error(String(error))
  } finally {
    saving.value = false
  }
}
</script>

<style scoped>
/* 栅格两侧留出的半个列间距不能让弹窗正文产生横向滚动。 */
.create-game-fields {
  overflow-x: clip;
}

.discovered-paths {
  width: 100%;
  margin-top: 8px;
}

.config-adapter {
  display: grid;
  gap: 8px;
  margin-bottom: 24px;
}

.config-section {
  padding: 14px 16px;
}

.config-section--collapsed {
  padding: 11px 16px;
}

.config-header {
  display: flex;
  align-items: center;
  min-height: 32px;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
  cursor: pointer;
  user-select: none;
}

.config-header-title {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  min-width: 0;
}

.collapse-chevron {
  display: inline-flex;
  align-items: center;
  font-size: 11px;
  color: var(--ant-color-text-secondary);
}

.config-header-title h3 {
  margin: 0;
  font-size: 14px;
  font-weight: 600;
  color: var(--ant-color-text);
}

.config-summary {
  font-size: 12px;
  color: var(--ant-color-text-secondary);
}

.config-form-body {
  margin-top: 14px;
  padding-top: 14px;
  border-top: 1px solid var(--ant-color-border-secondary);
}
</style>
