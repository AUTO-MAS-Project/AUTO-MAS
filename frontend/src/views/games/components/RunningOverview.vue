<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, shallowRef } from 'vue'
import { useI18n } from 'vue-i18n'
import { beginAnalyticsOperation } from '@/utils/analytics'
import { NoData } from '@/components/ui'
import { gameDevices, type GameRow } from '@/types/games'
import type { OverviewTarget } from '../../../../electron/services/gameOverviewProtocol'
import OverviewCard from './OverviewCard.vue'

const props = defineProps<{ rows: readonly GameRow[]; toolbar?: HTMLElement }>()
const { t } = useI18n()
const api = window.electronAPI?.gameOverview
const opened = beginAnalyticsOperation('game_overview_opened')
const preference = 'auto-mas.games.overview.disabled'
function loadDisabled(): string[] {
  try {
    const value: unknown = JSON.parse(localStorage.getItem(preference) ?? '[]')
    return Array.isArray(value)
      ? value.filter((item): item is string => typeof item === 'string')
      : []
  } catch {
    return []
  }
}
const disabled = ref(loadDisabled())
const devices = shallowRef<OverviewTarget[] | null>(null)
const desktopId = ref<number | null>(null)
const loading = ref(!!api)
const failed = ref(false)
const pageVisible = ref(!document.hidden)
let revision = 0
let timer: ReturnType<typeof setTimeout>
let unsubscribe: (() => void) | undefined
let mounted = true
function id(target: OverviewTarget) {
  return target.kind === 'desktop' ? 'desktop' : target.gameId + '/' + target.deviceId
}
function label(target: OverviewTarget) {
  return target.kind === 'desktop'
    ? t('core.games.overview.desktop')
    : target.installation + ' · ' + target.name
}
const cached = computed<OverviewTarget[]>(() =>
  props.rows.flatMap(row =>
    gameDevices(row)
      .filter(device => device.document.info?.status === 0)
      .map(device => ({
        kind: 'device' as const,
        gameId: row.uid,
        deviceId: device.uid,
        name: device.document.info?.name ?? '',
        installation: row.document.info?.name ?? '',
        preview: false,
      }))
  )
)
const targets = computed<OverviewTarget[]>(() => [
  ...(desktopId.value !== null ? [{ kind: 'desktop' as const, sessionId: desktopId.value }] : []),
  ...(devices.value ?? cached.value),
])
const selected = computed(() =>
  targets.value.filter(target => !disabled.value.includes(id(target)))
)
function toggle(key: string) {
  disabled.value = disabled.value.includes(key)
    ? disabled.value.filter(value => value !== key)
    : [...disabled.value, key]
  try {
    localStorage.setItem(preference, JSON.stringify(disabled.value))
  } catch {
    /* The session preference still applies. */
  }
}
async function refresh() {
  const generation = ++revision
  clearTimeout(timer)
  if (!api || !pageVisible.value) return
  try {
    const rows = await api.targets()
    if (!mounted || revision !== generation) return
    devices.value = rows.devices
    desktopId.value = rows.desktopId
    failed.value = rows.available && rows.devices === null
    opened.finish({
      outcome: !rows.available ? 'unsupported' : failed.value ? 'partial' : 'success',
    })
  } catch {
    if (mounted && revision === generation) {
      devices.value = null
      desktopId.value = null
      failed.value = true
      opened.finish({ outcome: 'failure' })
    }
  } finally {
    if (mounted && revision === generation) {
      loading.value = false
      timer = setTimeout(refresh, 5000)
    }
  }
}
function visibility() {
  pageVisible.value = !document.hidden
  void refresh()
}
onMounted(() => {
  if (!api) opened.finish({ outcome: 'blocked' })
  document.addEventListener('visibilitychange', visibility)
  unsubscribe = api?.onChanged(reason => {
    if (reason === 'visibility') devices.value = []
    desktopId.value = null
    void refresh()
  })
  void refresh()
})
onBeforeUnmount(() => {
  opened.finish({ outcome: 'cancelled' })
  mounted = false
  revision++
  clearTimeout(timer)
  unsubscribe?.()
  document.removeEventListener('visibilitychange', visibility)
})
</script>
<template>
  <section class="overview">
    <Teleport v-if="toolbar" :to="toolbar">
      <a-popover trigger="click" placement="bottomRight">
        <template #content>
          <div class="choices">
            <a-checkbox
              v-for="target in targets"
              :key="id(target)"
              :checked="!disabled.includes(id(target))"
              @change="toggle(id(target))"
              >{{ label(target) }}</a-checkbox
            >
          </div>
        </template>
        <a-button :disabled="!targets.length">{{ t('core.games.overview.targets') }}</a-button>
      </a-popover>
    </Teleport>
    <a-alert
      v-if="failed"
      type="warning"
      show-icon
      :message="t('core.games.overview.fetchFailed')"
    />
    <a-spin v-if="loading" />
    <div v-else-if="selected.length" class="cards">
      <OverviewCard
        v-for="target in selected"
        :key="id(target)"
        :target="target"
        :label="label(target)"
        :page-visible="pageVisible"
      />
    </div>
    <NoData
      v-else
      :title="t(targets.length ? 'core.games.overview.noneSelected' : 'core.games.overview.empty')"
    />
  </section>
</template>
<style scoped>
.overview {
  flex: 1;
  min-height: 0;
  overflow: auto;
}

.cards {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(min(100%, 300px), 1fr));
  gap: 16px;
  align-content: start;
}
.choices {
  display: grid;
  gap: 8px;
}
</style>
