<template>
  <PageSurface
    padding="none"
    :scrollable="false"
    class="script-bin"
    :aria-label="t('core.comp.scripts')"
  >
    <div class="bin-head">
      <h2>{{ t('core.timeline.bin.title') }}</h2>
      <a-input
        v-model:value="keyword"
        class="app-tonal-input bin-search"
        allow-clear
        :placeholder="t('core.timeline.bin.search')"
        :aria-label="t('core.timeline.bin.search')"
      >
        <template #prefix><SearchOutlined /></template>
      </a-input>
      <a-button
        type="text"
        class="bin-add"
        :title="t('core.timeline.bin.addFile')"
        :aria-label="t('core.timeline.bin.addFile')"
        @click="addFile"
      >
        <template #icon><PlusOutlined /></template>
      </a-button>
    </div>

    <div v-if="rows.length" class="bin-filters" role="group">
      <button
        v-for="entry in filters"
        :key="entry.value"
        type="button"
        :class="{ on: filter === entry.value }"
        :aria-pressed="filter === entry.value"
        @click="filter = entry.value"
      >
        <span>{{ entry.label }}</span
        ><em>{{ entry.count }}</em>
      </button>
    </div>

    <div class="bin-list">
      <template v-for="row in shown" :key="row.key">
        <div
          class="bin-row"
          :class="{ on: isSelected(row) }"
          tabindex="0"
          :aria-label="row.name"
          @pointerdown="drag($event, row)"
          @click="select(row)"
          @keydown.enter.self="select(row)"
        >
          <RunIcon :script-id="row.script?.id" class="bin-icon" />
          <div class="bin-text">
            <div class="bin-name">
              <b :title="row.name">{{ row.name }}</b>
              <a-tag class="bin-type">{{ row.typeLabel }}</a-tag>
            </div>
            <div class="bin-sub">
              <template v-if="row.lane !== null">
                <i class="lane-dot" :style="{ background: laneColor(row.lane) }"></i>
                <span :title="row.file ?? undefined">{{ row.file ?? laneName(row.lane) }}</span>
              </template>
              <em v-else>{{ t('core.timeline.panel.noDevice') }}</em>
              <button
                v-if="row.users.length > 1"
                type="button"
                :aria-expanded="opened.has(row.key)"
                @pointerdown.stop
                @click.stop="toggleOpen(row.key)"
              >
                {{ t('core.scheduler.scope.accounts', { count: row.users.length }) }}
                <UpOutlined v-if="opened.has(row.key)" /><DownOutlined v-else />
              </button>
              <em v-if="!row.planned && row.lane !== null">{{
                t('core.timeline.bin.unplanned')
              }}</em>
            </div>
          </div>
          <span v-if="row.estimate !== null" class="bin-time">{{
            t('core.timeline.panel.length.minutes', { minutes: row.estimate })
          }}</span>
          <button
            v-if="canRun(row)"
            type="button"
            class="bin-run"
            :title="t('core.timeline.panel.runNow')"
            :aria-label="t('core.timeline.panel.runNow')"
            :aria-busy="isStarting(row)"
            @pointerdown.stop
            @click.stop="run(row)"
          >
            <LoadingOutlined v-if="isStarting(row)" /><CaretRightFilled v-else />
          </button>
        </div>
        <div v-if="opened.has(row.key)" class="bin-users">
          <div
            v-for="user in row.users"
            :key="user.id"
            class="bin-user"
            :class="{ off: !user.enabled }"
            @pointerdown="user.enabled && drag($event, row, user.id)"
            @click="user.enabled && ctx.selectScript(row.key, user.id)"
          >
            <UserOutlined /><b :title="user.name">{{ user.name }}</b>
            <button
              v-if="user.enabled && row.lane !== null"
              type="button"
              class="bin-run"
              :title="t('core.timeline.panel.runNow')"
              :aria-label="t('core.timeline.panel.runNow')"
              :aria-busy="ctx.isStarting(row.key, [user.id])"
              @pointerdown.stop
              @click.stop="ctx.start(row.key, [user.id])"
            >
              <LoadingOutlined v-if="ctx.isStarting(row.key, [user.id])" />
              <CaretRightFilled v-else />
            </button>
          </div>
        </div>
      </template>

      <button v-if="filter === 'file'" type="button" class="bin-add-file" @click="addFile">
        <PlusOutlined />{{ t('core.timeline.bin.addFile') }}
      </button>
      <div v-else-if="!rows.length" class="bin-none">
        <NoData :image-style="{ height: '80px' }" :description="false" />
      </div>
      <p v-else-if="!shown.length" class="bin-empty">{{ t('core.timeline.bin.noMatch') }}</p>
    </div>

    <div
      class="bin-power"
      :class="{ off: power === PowerSignal.NO_ACTION }"
      @pointerdown="power !== PowerSignal.NO_ACTION && startBinDrag($event, { power })"
    >
      <RunIcon power="any" class="bin-power-icon" />
      <b :title="powerLabel">{{ powerLabel }}</b>
      <span @pointerdown.stop>
        <a-select
          v-model:value="power"
          class="bin-power-select"
          :dropdown-match-select-width="false"
          :aria-label="t('core.queue.afterDone')"
          :options="powerOptions"
        />
      </span>
    </div>
  </PageSurface>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import {
  CaretRightFilled,
  DownOutlined,
  LoadingOutlined,
  PlusOutlined,
  SearchOutlined,
  UpOutlined,
  UserOutlined,
} from '@ant-design/icons-vue'
import { PowerSignal } from '@/api'
import { PageSurface } from '@/components/ui'
import { POWER_ACTION_LABEL_KEY } from '@/views/scheduler/schedulerConstants'
import { useTimelineContext } from '../context'
import { enabledUsers } from '../model/runRules'
import { useLaneColor } from '../useLaneViews'
import RunIcon from './RunIcon.vue'

import { BIN_FILTERS, binRows, matchFilter, matchKeyword } from './scriptBinModel'
import type { BinFilter, BinRow } from './scriptBinModel'
import { startBinDrag } from './useBoardDrag'
import { useScriptFile } from './useScriptFile'
import { useScriptLook } from './useScriptLook'
import { useTimelineWords } from './useTimelineWords'

const ctx = useTimelineContext()
const { t, laneName } = useTimelineWords()
const laneColor = useLaneColor()
const lookOf = useScriptLook()
const { pickScriptFile } = useScriptFile()

const keyword = ref('')
const filter = ref<BinFilter>('all')
const opened = ref(new Set<string>())
// 和新建队列一样，没选过就是不做什么
const power = ref<PowerSignal>(PowerSignal.NO_ACTION)

const rows = computed(() =>
  binRows(ctx.scripts.value, ctx.files.value, ctx.plan.value).map(row => ({
    ...row,
    typeLabel: row.script ? lookOf(row.script).label : t('core.timeline.bin.fileType'),
  }))
)
const filters = computed(() =>
  BIN_FILTERS.map(value => ({
    value,
    label: t(`core.timeline.bin.filter.${value}`),
    count: rows.value.filter(row => matchFilter(row, value)).length,
  }))
)
const shown = computed(() =>
  rows.value.filter(
    row => matchFilter(row, filter.value) && matchKeyword(row, keyword.value, row.typeLabel)
  )
)
/** 选了还不算数，要拖上去才登记 */
const powerLabel = computed(() =>
  t(
    power.value === PowerSignal.NO_ACTION
      ? 'core.timeline.bin.power'
      : 'core.timeline.bin.dragPower'
  )
)
const powerOptions = computed(() =>
  Object.values(PowerSignal).map(value => ({ value, label: t(POWER_ACTION_LABEL_KEY[value]) }))
)

const isSelected = (row: BinRow) =>
  row.script
    ? ctx.selection.value.scriptId === row.script.id
    : ctx.current.value?.file === row.file ||
      ctx.itemOf(ctx.selection.value.itemId)?.file === row.file

function toggleOpen(key: string) {
  const next = new Set(opened.value)
  if (!next.delete(key)) next.add(key)
  opened.value = next
}

/** 右上正勾着它的账号，左上点运行、往下拖都按勾的来；一个都没勾是空的，两样都不能用。 */
function ticked(row: BinRow): string[] | null {
  const here = ctx.picking.value && ctx.selection.value.scriptId === row.key
  return here ? ctx.picks.value : null
}

function drag(event: PointerEvent, row: BinRow, userId?: string) {
  if (row.file) return startBinDrag(event, { file: row.file })
  // 没选模拟器的不知道放哪一行
  if (row.lane === null) return
  const users = userId ? [userId] : ticked(row)
  if (users?.length !== 0) startBinDrag(event, { scriptId: row.key, users })
}

const fileItem = (path: string) =>
  ctx.plan.value.queues.flatMap(queue => queue.items).find(item => item.file === path)

function select(row: BinRow) {
  if (row.script) ctx.selectScript(row.script.id)
  else if (row.file) ctx.selectFile(row.file)
}

/** 脚本文件只能连着后面的一起跑，后面还有别的就不在这里给按钮；运行后脚本单独跑不了。 */
function canRun(row: BinRow): boolean {
  if (row.script)
    return row.lane !== null && enabledUsers(row.script).length > 0 && ticked(row)?.length !== 0
  const item = row.file ? fileItem(row.file) : undefined
  return !!item && item.role !== 'after' && ctx.queueOf(item.id)?.items.at(-1) === item
}

function isStarting(row: BinRow): boolean {
  if (row.script) return ctx.isStarting(row.script.id, ticked(row))
  const item = row.file && fileItem(row.file)
  return !!item && ctx.isStarting(item.id)
}

function run(row: BinRow) {
  if (row.script) return ctx.start(row.script.id, ticked(row))
  const item = row.file && fileItem(row.file)
  return item ? ctx.startFrom(item.id) : undefined
}

async function addFile() {
  const path = await pickScriptFile()
  if (!path) return
  ctx.addFile(path)
  filter.value = 'file'
  keyword.value = ''
}
</script>

<style scoped src="./scriptBin.css"></style>
<style scoped src="./laneDot.css"></style>
