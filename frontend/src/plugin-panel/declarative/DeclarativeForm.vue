<script setup lang="ts">
import { triggerBusy } from '@/core/services/backgroundTasks'
import { computed, useId, watch } from 'vue'
import '../../core/ui/declarativeTypography.css'
import './declarativeGrid.css'
import { useI18n } from 'vue-i18n'
import type { UiSection, UiStep } from '@/api'
import {
  useDeclarativeOptions,
  type DeclarativeHint,
  type DeclarativeOptions,
} from '@/plugin-panel/declarative/useDeclarativeOptions'
import DeclarativeTable, { type DeclarativeTableHint } from './DeclarativeTable.vue'
import {
  declarativeLayout,
  configurationFieldSpan,
  groupEnable,
  groupFieldRows,
  useDeclarativeSteps,
} from './declarativeLayout'
import { SectionCard } from '@/shared/ui'
import type { SettingsChange } from '@/core/plugins/usePluginSettingsDraft'
import DeclarativeField from './DeclarativeField.vue'
import AccountConfigSource from './AccountConfigSource.vue'
import AccountInfoFields from './AccountInfoFields.vue'
import DocLink from '@/core/ui/DocLink.vue'
import ScriptHooksFields from '@/plugin-panel/widgets/ScriptHooksFields.vue'
import { createDeclarativeI18n, type DeclarativeI18nScope } from './declarativeI18n'

const props = withDefaults(
  defineProps<{
    groups: Array<{ name: string; hints: DeclarativeHint[] }>
    tables?: DeclarativeTableHint[]
    steps?: UiStep[]
    sections?: Record<string, UiSection>
    pluginName?: string | null
    options?: DeclarativeOptions
    blockMode?: boolean
    hideGroupTitle?: boolean
    userInfoPreset?: boolean
    setupMode?: boolean
    submitDisabled?: boolean
    submitting?: boolean
    errors?: Record<string, string>
    values: Record<string, Record<string, unknown>>
    runningKey?: string | null
    activeFields?: string[]
    uid: string
    namespace: string
    scope: DeclarativeI18nScope
    disabled?: boolean
  }>(),
  {
    tables: () => [],
    steps: () => [],
    sections: () => ({}),
    pluginName: null,
    options: undefined,
    errors: () => ({}),
    runningKey: null,
    activeFields: () => [],
  }
)

const { t, te, locale } = useI18n()
const i18n = computed(() =>
  createDeclarativeI18n(t, te, locale.value, props.namespace, props.scope)
)
const emit = defineEmits<{
  'update:value': [group: string, field: string, value: unknown]
  'update:optionsInvalid': [invalid: boolean]
  commit: [group: string, field: string]
  action: [group: string, hint: DeclarativeHint, owner?: SettingsChange]
  finish: []
}>()
// 动态选项按当前插件配置、字段声明和依赖值查询。
const target = computed(() => ({
  ...props.values,
  uid: props.uid,
  pluginName: props.pluginName,
  ui: { hints: Object.fromEntries(props.groups.map(group => [group.name, group.hints])) },
}))
const { optionsFor, stateFor, validationErrors, optionsInvalid } =
  props.options ?? useDeclarativeOptions(target)
if (!props.options)
  watch(optionsInvalid, invalid => emit('update:optionsInvalid', invalid), { immediate: true })
const translatedOptions = (group: string, hint: DeclarativeHint) =>
  optionsFor(group, hint).map(option => ({
    ...option,
    // 缺少词条时保留动态选项的后端名称。
    label: i18n.value.config(`${group}.${hint.field}.options.${option.value}`) ?? option.label,
  }))

const layout = computed(() =>
  declarativeLayout(props.groups, props.tables, props.steps, props.sections)
)
const { current, collapsed } = useDeclarativeSteps(
  layout,
  () => props.uid,
  () => props.errors
)
const stepItems = computed(() =>
  layout.value.steps.map(step => ({
    title: i18n.value.config(`steps.${step.key}.label`) ?? (step.title || step.key),
    disabled: props.disabled,
  }))
)
const wizard = computed(() => !props.blockMode && (props.setupMode || stepItems.value.length > 1))

// 托管、账号和工具页已有整页容器，分组共用通栏样式，保留独立的向导流程。
const sectionVariant = computed(() =>
  props.blockMode || props.scope === 'script' || props.scope === 'user' || props.scope === 'tools'
    ? 'plain'
    : 'card'
)
const formId = useId()
function sectionTitle(name: string) {
  return i18n.value.config(`${name}.label`) ?? name
}
const cards = computed(() =>
  (props.blockMode ? layout.value.cards : (layout.value.steps[current.value]?.cards ?? [])).map(
    (card, index) => {
      const name = 'group' in card ? card.group.name : card.table.key
      return {
        ...card,
        id: `${formId}-section-${index}`,
        title: name ? sectionTitle(name) : t('core.plugins.table'),
      }
    }
  )
)
const scriptHookHints = computed(() =>
  props.userInfoPreset
    ? (props.groups
        .find(group => group.name === 'info')
        ?.hints.filter(hint =>
          [
            'if_script_before_task',
            'script_before_task',
            'if_script_after_task',
            'script_after_task',
          ].includes(hint.field ?? '')
        ) ?? [])
    : []
)
const scriptHooksIndex = computed(() => {
  const notify = cards.value.findIndex(card => 'group' in card && card.group.name === 'notify')
  return notify < 0 ? cards.value.length : notify
})

function actionBusy(group: string, hint: DeclarativeHint) {
  const key = `${group}.${hint.field}`
  return triggerBusy(hint) || props.activeFields.includes(key) || props.runningKey === key
}

function fieldBindings(group: string, hint: DeclarativeHint) {
  const field = hint.field ?? ''
  const key = `${group}.${field}`
  const state = stateFor(group, hint)
  const action = layout.value.actions.get(key)
  return {
    group,
    hint,
    namespace: props.namespace,
    scope: props.scope,
    value: props.values[group]?.[field],
    options: translatedOptions(group, hint),
    disabled: props.disabled,
    loading: actionBusy(group, hint) || state?.loading.value,
    error: props.errors[key] || validationErrors.value[key] || state?.error.value || undefined,
    retry: state?.error.value ? state.execute : undefined,
    onOptionsOpen: state?.refreshOnOpen,
    onCommit: () => emit('commit', group, field),
    onBlur: () => emit('commit', group, field),
    onAction: () => emit('action', group, hint),
    inlineAction: action && {
      ...action,
      loading: actionBusy(action.group, action.hint),
      run: () => emit('action', action.group, action.hint, { group, field }),
    },
  }
}
</script>

<template>
  <section class="plugin-form" :aria-label="t('core.plugins.settingsForm')">
    <div class="section-list">
      <a-steps
        v-if="!blockMode && stepItems.length > 1"
        v-model:current="current"
        :items="stepItems"
        size="small"
      />
      <template v-for="(section, index) in cards" :key="section.key">
        <ScriptHooksFields
          v-if="scriptHookHints.length && index === scriptHooksIndex"
          :values="values.info ?? {}"
          :hints="scriptHookHints"
          :namespace="namespace"
          :errors="errors"
          :disabled="disabled"
          @update:value="(group, field, value) => emit('update:value', group, field, value)"
          @commit="(group, field) => emit('commit', group, field)"
        />
        <slot
          :name="'group' in section ? `group-${section.group.name}` : `table-${section.table.key}`"
        >
          <DeclarativeTable
            v-if="'table' in section"
            v-model:collapsed="collapsed[section.key]"
            :collapsible="section.collapsible"
            :id="section.id"
            :table="section.table"
            :variant="sectionVariant"
            :column-types="section.columnTypes"
            :title="section.title"
            :namespace="namespace"
            :scope="scope"
            @update:value="(group, field, value) => emit('update:value', group, field, value)"
          >
            <template #cell="{ group, field, update }">
              <DeclarativeField
                v-if="layout.hintFor(group, field)"
                v-bind="fieldBindings(group, layout.hintFor(group, field)!)"
                table-cell
                @update:value="update"
              />
            </template>
          </DeclarativeTable>
          <SectionCard
            v-else
            :id="section.id"
            v-model:collapsed="collapsed[section.key]"
            :variant="sectionVariant"
            :title="hideGroupTitle ? undefined : section.title"
            :collapsible="section.collapsible"
          >
            <template
              v-if="groupEnable(section.group) || i18n.config(`${section.group.name}.doc`)"
              #actions
            >
              <DocLink
                v-if="i18n.config(`${section.group.name}.doc`)"
                :url="i18n.config(`${section.group.name}.doc`)!"
                entry-source="script"
              />
              <DeclarativeField
                v-if="groupEnable(section.group)"
                hide-label
                v-bind="fieldBindings(section.group.name, groupEnable(section.group)!)"
                @update:value="emit('update:value', section.group.name, 'enabled', $event)"
              />
            </template>
            <AccountInfoFields
              v-if="userInfoPreset && section.group.name === 'info'"
              :hints="section.group.hints.filter(hint => hint !== groupEnable(section.group))"
            >
              <template #field="{ hint }">
                <DeclarativeField
                  v-bind="fieldBindings('info', hint)"
                  @update:value="emit('update:value', 'info', hint.field ?? '', $event)"
                />
              </template>
            </AccountInfoFields>
            <div v-else class="declarative-group-fields">
              <div
                v-for="(row, rowIndex) in groupFieldRows(section.group)"
                :key="rowIndex"
                class="config-field-grid"
              >
                <DeclarativeField
                  v-for="hint in row"
                  :key="hint.field"
                  v-bind="fieldBindings(section.group.name, hint)"
                  class="config-field-grid-item"
                  :style="{ '--config-field-span': configurationFieldSpan(hint) }"
                  @update:value="emit('update:value', section.group.name, hint.field ?? '', $event)"
                >
                  <template
                    v-if="$slots[`field-action-${section.group.name}-${hint.field}`]"
                    #append
                  >
                    <slot :name="`field-action-${section.group.name}-${hint.field}`" />
                  </template>
                </DeclarativeField>
              </div>
            </div>
          </SectionCard>
          <AccountConfigSource
            v-if="'group' in section && userInfoPreset && section.group.name === 'info'"
            :variant="sectionVariant"
            :hints="section.group.hints"
            :values="values.info ?? {}"
            :options-for="hint => translatedOptions('info', hint)"
            :state-for="stateFor"
            :disabled="disabled"
            :errors="{ ...validationErrors, ...errors }"
            @change="
              (field, value) => {
                emit('update:value', 'info', field, value)
                emit('commit', 'info', field)
              }
            "
          />
        </slot>
      </template>
      <ScriptHooksFields
        v-if="scriptHookHints.length && scriptHooksIndex === cards.length"
        :values="values.info ?? {}"
        :hints="scriptHookHints"
        :namespace="namespace"
        :errors="errors"
        :disabled="disabled"
        @update:value="(group, field, value) => emit('update:value', group, field, value)"
        @commit="(group, field) => emit('commit', group, field)"
      />
      <a-flex
        v-if="!blockMode && (wizard || $slots.actions)"
        justify="end"
        align="center"
        gap="small"
      >
        <slot name="actions" :wizard="wizard" />
        <template v-if="wizard">
          <a-button
            v-if="stepItems.length > 1"
            :disabled="disabled || current === 0"
            @click="current--"
          >
            {{ t('core.edit.previousStep') }}
          </a-button>
          <a-button
            v-if="current < stepItems.length - 1"
            type="primary"
            :disabled="disabled"
            @click="current++"
          >
            {{ t('core.edit.next') }}
          </a-button>
          <a-button
            v-else
            type="primary"
            :disabled="disabled || optionsInvalid || submitDisabled"
            :loading="submitting"
            @click="emit('finish')"
          >
            {{ t('core.taskboard.complete') }}
          </a-button>
        </template>
      </a-flex>
      <slot v-if="!blockMode" name="footer" :wizard="wizard" />
    </div>
  </section>
</template>

<style scoped>
.plugin-form {
  width: 100%;
}
.declarative-group-fields {
  display: grid;
  gap: 24px;
}

.section-list {
  display: flex;
  flex-direction: column;
  gap: 32px;
  min-width: 0;
}
.section-list > :deep(.ui-section-card) {
  margin-bottom: 0;
}
</style>
