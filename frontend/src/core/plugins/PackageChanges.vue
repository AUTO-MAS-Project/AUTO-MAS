<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import {
  ArrowRightOutlined,
  CheckCircleFilled,
  PlusOutlined,
  SwapOutlined,
  MinusOutlined,
} from '@ant-design/icons-vue'
import {
  canonicalPackage,
  type ConflictPlugin,
  type StartupPlan,
} from '../../../electron/services/runtime/pluginConflictReport'

const props = defineProps<{
  changes: StartupPlan['changes']
  choices: readonly ConflictPlugin[]
  temporary?: boolean
  linked: ReadonlyMap<string, readonly string[]>
}>()
const { t, te, locale } = useI18n()
const byPackage = computed(
  () => new Map(props.choices.map(p => [canonicalPackage(p.packageName), p]))
)
const byName = computed(() => new Map(props.choices.map(p => [p.pluginName, p])))
// 从旧版本首次补装时尚未取得插件元数据。启动词表只补显示名，不参与选包。
function nameOf(id: string) {
  const p = byName.value.get(id)
  const translated =
    p?.displayNameI18n?.[locale.value.replace('-', '_')] ||
    p?.displayNameI18n?.[locale.value] ||
    p?.displayNameI18n?.[locale.value.split('-')[0]!]
  if (translated) return translated
  if (p?.displayName && p.displayName !== id) return p.displayName
  const label = 'bootstrap.environment.plugins.' + id
  if (te(label)) return t(label)
  return id
    .split(/[_-]/)
    .map(word =>
      word.length <= 5 ? word.toUpperCase() : word.charAt(0).toUpperCase() + word.slice(1)
    )
    .join(' ')
}
function impact(data: ConflictPlugin['affectedData'] | undefined) {
  if (!data) return t('bootstrap.pluginConflict.affectedUnknown')
  return (
    (['scripts', 'plans', 'games', 'tools'] as const)
      .flatMap(key => (data[key] ? [t(`bootstrap.pluginBatch.${key}`, { count: data[key] })] : []))
      .join(' · ') || t('bootstrap.pluginBatch.noImpact')
  )
}
const rows = computed(() => {
  const removed = props.changes.uninstalls.map(id => {
    const choice = byName.value.get(id)
    return {
      id,
      choice,
      previous: choice?.installedVersion,
      version: undefined,
      action: 'uninstall',
    }
  })
  const changed = props.changes.resolved.flatMap(item => {
    const choice = byPackage.value.get(canonicalPackage(item.packageName))
    if (!choice) return []
    const previous = item.installedVersion || choice.installedVersion
    return [
      {
        id: choice.pluginName,
        choice,
        previous,
        version: item.version,
        action: previous ? 'update' : 'install',
      },
    ]
  })
  return [...removed, ...changed]
})
const dependencies = computed(() =>
  props.changes.resolved.filter(item => !byPackage.value.has(canonicalPackage(item.packageName)))
)
const count = computed(() => dependencies.value.length + (props.changes.removed?.length ?? 0))
</script>
<template>
  <section class="packages">
    <div v-if="rows.length" class="heading">
      <strong>{{ t('bootstrap.pluginBatch.changes') }}</strong>
      <span>{{ rows.length }}</span>
    </div>
    <p v-else class="unchanged"><CheckCircleFilled />{{ t('bootstrap.environment.unchanged') }}</p>
    <p v-if="temporary && changes.uninstalls.length" class="warning">
      {{ t('bootstrap.pluginBatch.temporaryHint') }}
    </p>
    <p v-for="[name, roots] in linked" :key="name" class="relationship">
      {{
        t(
          changes.uninstalls.includes(name)
            ? 'bootstrap.pluginBatch.linked'
            : 'bootstrap.pluginBatch.retained'
        )
      }}
      · {{ roots.map(nameOf).join(', ') }} → {{ nameOf(name) }}
    </p>
    <ul v-if="rows.length" class="rows">
      <li v-for="row in rows" :key="row.id" :class="row.action">
        <span class="symbol" aria-hidden="true">
          <PlusOutlined v-if="row.action === 'install'" /><MinusOutlined
            v-else-if="row.action === 'uninstall'"
          /><SwapOutlined v-else />
        </span>
        <div class="description">
          <strong>{{ nameOf(row.id) }}</strong>
          <span>{{ impact(row.choice?.affectedData) }}</span>
        </div>
        <div class="versions">
          <span v-if="row.previous" class="previous">{{ row.previous }}</span>
          <ArrowRightOutlined v-if="row.previous && row.version" />
          <span v-if="row.version">{{ row.version }}</span>
        </div>
        <span class="action">{{
          t(
            `bootstrap.pluginBatch.${temporary && row.action === 'uninstall' ? 'temporary' : row.action}`
          )
        }}</span>
      </li>
    </ul>
    <details v-if="count">
      <summary>{{ t('bootstrap.pluginConflict.dependencyChanges', { count }) }}</summary>
      <div v-for="item in changes.removed" :key="item.packageName">
        {{ t('bootstrap.pluginBatch.uninstall') }} ·
        <code>{{ item.packageName }}=={{ item.version }}</code>
      </div>
      <div v-for="item in dependencies" :key="item.packageName">
        {{
          t(
            item.installedVersion ? 'bootstrap.pluginBatch.update' : 'bootstrap.pluginBatch.install'
          )
        }}
        ·
        <code
          ><template v-if="item.installedVersion">{{ item.installedVersion }} → </template
          >{{ item.packageName }}=={{ item.version }}</code
        >
      </div>
    </details>
  </section>
</template>
<style scoped>
.packages {
  container-type: inline-size;
  color: var(--ant-color-text);
  font-size: 14px;
}
.heading,
.unchanged,
.versions {
  display: flex;
  align-items: center;
  gap: 8px;
}
.heading {
  margin-bottom: 10px;
}
.heading span {
  font-size: 12px;
  padding: 1px 7px;
  border-radius: 10px;
  background: var(--ant-color-fill-tertiary);
}
.unchanged,
.relationship,
.warning {
  margin: 0 0 10px;
  padding: 12px;
  border-radius: 8px;
  background: var(--ant-color-fill-quaternary);
}
.unchanged:last-child {
  margin: 0;
}
.unchanged :deep(.anticon) {
  color: var(--ant-color-success);
}
.warning {
  background: var(--ant-color-warning-bg);
  color: var(--ant-color-warning-text);
}
.rows {
  padding: 0;
  margin: 0;
  list-style: none;
  border: 1px solid var(--ant-color-border-secondary);
  border-radius: 10px;
  overflow: hidden;
}
li {
  display: grid;
  grid-template-columns: 32px minmax(0, 1fr) minmax(0, auto) minmax(0, auto);
  align-items: center;
  gap: 12px;
  padding: 11px 14px;
  --accent: var(--ant-color-primary-text);
  --tint: var(--ant-color-primary-bg);
}
li + li {
  border-top: 1px solid var(--ant-color-border-secondary);
}
li.install {
  --accent: var(--ant-color-success-text);
  --tint: var(--ant-color-success-bg);
}
li.uninstall {
  --accent: var(--ant-color-error-text);
  --tint: var(--ant-color-error-bg);
}
.symbol,
.action {
  background: var(--tint);
  color: var(--accent);
  font-size: 12px;
}
.symbol {
  display: grid;
  place-items: center;
  width: 32px;
  height: 32px;
  border-radius: 9px;
  font-size: 16px;
}
.action {
  padding: 3px 8px;
  border-radius: 5px;
  text-align: center;
  max-width: 9em;
}
.description {
  display: grid;
  gap: 3px;
}
.description span,
.previous,
details {
  color: var(--ant-color-text-secondary);
  font-size: 12px;
}
.versions {
  font-variant-numeric: tabular-nums;
  font-size: 13px;
  flex-wrap: wrap;
  justify-content: end;
  max-width: 16em;
}
details {
  margin-top: 12px;
}
summary {
  cursor: pointer;
  font-size: 13px;
  padding: 4px 0;
}
details div {
  padding: 4px 0;
}
@container (max-width:500px) {
  li {
    grid-template-columns: minmax(0, 1fr) auto;
    gap: 4px 10px;
  }
  .symbol {
    display: none;
  }
  .versions {
    grid-row: 2;
    justify-content: start;
  }
  .action {
    grid-column: 2;
    grid-row: 1 / 3;
  }
}
</style>
