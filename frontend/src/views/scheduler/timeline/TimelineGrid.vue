<template>
  <div class="timeline-grid" :class="[`mode-${mode}`, { zoomed: !isFullDay(hours) }]">
    <div ref="inner" class="grid-inner">
      <div v-if="$slots.hours" class="hours-row">
        <div class="hours-head"><slot name="hours-head" /></div>
        <div class="hours-track"><slot name="hours" /></div>
      </div>
      <div class="timeline-axis">
        <span
          v-for="tick in ticks"
          :key="tick.minutes"
          :class="{ minor: tick.minor }"
          :style="{ left: `${tick.left}%` }"
        >
          {{ tick.label }}
        </span>
      </div>
      <div
        v-for="row in view.rows"
        :key="row.key"
        class="timeline-row"
        :class="{
          'is-today': row.isToday,
          'is-focus': focusQueueId !== null && row.queueId === focusQueueId,
          'two-lanes': captionLanes(row).twoLanes,
        }"
      >
        <div class="row-label">
          <span
            v-if="row.avatar"
            class="row-avatar"
            :style="{ background: row.color ?? '#8c8c8c' }"
          >
            {{ row.avatar }}
          </span>
          <div class="row-text">
            <a
              v-if="row.queueId"
              class="row-title row-link"
              :href="queueLink(row.queueId)"
              :title="t(`${K}openQueue`)"
              >{{ row.title }}</a
            >
            <div v-else class="row-title">{{ row.title || t(`${K}otherRuns`) }}</div>
            <div v-if="rowSubtitle(row)" class="row-subtitle">{{ rowSubtitle(row) }}</div>
          </div>
        </div>
        <div class="row-track">
          <span
            v-for="tick in ticks"
            :key="tick.minutes"
            class="track-line"
            :class="{ minor: tick.minor }"
            :style="{ left: `${tick.left}%` }"
          />
          <span v-if="resetAt !== null" class="reset-line" :style="{ left: `${resetAt}%` }" />
          <span
            v-for="band in row.bands.filter(visible)"
            :key="band.key"
            class="conflict-band"
            :style="spanStyle(band)"
          />
          <template v-for="block in row.blocks" :key="`${block.key}-wait`">
            <span
              v-if="block.wait && visible(block.wait)"
              class="block-wait"
              :style="spanStyle(block.wait)"
            />
          </template>
          <a-tooltip v-for="block in shownBlocks(row)" :key="block.key" placement="top">
            <template #title>
              <div class="marker-tip">
                <b>{{ block.queueName }}</b>
                <div>{{ text.reason(block) }} · {{ text.caption(block) }}</div>
                <div v-if="block.kind === 'run' && block.plannedMs">
                  {{
                    t(`${K}plannedAt`, { time: text.planned(block.plannedMs, block.plannedWall) })
                  }}
                </div>
                <div v-if="block.planCount > 1 && block.earliestPlannedMs">
                  {{
                    t(`${K}mergedPlans`, {
                      count: block.planCount,
                      time: text.planned(block.earliestPlannedMs, block.earliestPlannedWall),
                    })
                  }}
                </div>
                <div v-if="block.miss">{{ text.missTip(block.miss) }}</div>
                <div v-if="block.resetTickLeft !== null">
                  {{ t(`${K}crossResetTip`, { time: resetTime }) }}
                </div>
                <div v-if="block.kind === 'plan' && !block.miss">
                  {{
                    block.estimatedSeconds
                      ? t(`${K}estimateTip`, { minutes: Math.round(block.estimatedSeconds / 60) })
                      : t(`${K}noEstimate`)
                  }}
                </div>
                <div v-if="block.runNames.length">
                  {{ t(`${K}runItems`) }}{{ block.runNames.join('、') }}
                </div>
                <div v-if="block.skippedNames.length">
                  {{ t(`${K}skippedItems`) }}{{ block.skippedNames.join('、') }}
                </div>
                <div v-if="!block.run && block.queueId" class="tip-action">
                  {{ t(`${K}planClickHint`) }}
                </div>
              </div>
            </template>
            <button
              type="button"
              class="timeline-block"
              :class="blockClass(block)"
              :style="blockStyle(block)"
              :aria-label="`${block.queueName} ${text.caption(block)}`"
              @click="onBlockClick(block)"
            >
              <span
                v-if="block.tickLeft !== null"
                class="block-tick"
                :style="{ left: `${block.tickLeft}%` }"
              />
              <span
                v-if="block.resetTickLeft !== null"
                class="block-reset"
                :style="{ left: `${block.resetTickLeft}%` }"
              />
              <span
                v-if="block.miss && MISS_ICONS[block.miss]"
                class="block-miss"
                aria-hidden="true"
              >
                {{ MISS_ICONS[block.miss] }}
              </span>
              <span v-if="block.skippedNames.length" class="block-skip">
                {{ t(`${K}skipCount`, { count: block.skippedNames.length }) }}
              </span>
            </button>
          </a-tooltip>
          <template v-if="mode === 'today'">
            <template v-for="caption in captionLanes(row).captions" :key="caption.key">
              <span
                v-if="caption.lane >= 0"
                class="block-caption"
                :class="[blockClass(caption.block), { flip: caption.flip }]"
                :style="{ left: caption.left, top: `${CAPTION_TOP + caption.lane * 15}px` }"
              >
                {{ caption.text }}
              </span>
            </template>
          </template>
          <span
            v-if="nowAt !== null && (mode === 'today' || view.nowRowKey === row.key)"
            class="now-line"
            :style="{ left: `${nowAt}%` }"
          />
        </div>
      </div>
      <div class="grid-footer">
        <span
          v-if="resetAt !== null"
          class="reset-label"
          :class="{ flip: resetFlip }"
          :style="{ left: `${resetAt}%` }"
        >
          {{ t(`${K}resetLine`, { time: resetTime }) }}
        </span>
        <span v-if="nowAt !== null" class="now-label" :style="{ left: `${nowAt}%` }">
          {{ t(`${K}nowLabel`, { time: text.time(nowMs) }) }}
        </span>
      </div>
    </div>
    <div v-if="view.startupQueues.length" class="startup-strip">
      <a-tag>{{ t(`${K}startupLabel`) }}</a-tag>
      <span>
        <i18n-t :keypath="`${K}startupText`" scope="global">
          <template #names>
            <template v-for="(queue, index) in view.startupQueues" :key="queue.queueId">
              <template v-if="index">、</template>
              <a :href="queueLink(queue.queueId, 'trigger')">{{ queue.name }}</a>
            </template>
          </template>
        </i18n-t>
      </span>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, useTemplateRef, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useElementSize, useWindowSize } from '@vueuse/core'
import { useRouter } from 'vue-router'
import {
  axisTicks,
  isFullDay,
  MISS_ICONS,
  resetLeft,
  zoomLeft,
  zoomWidth,
  type HourWindow,
  type TimelineBlock,
  type TimelineMode,
  type TimelineRow,
  type TimelineView,
} from './scheduleTimeline'
import { planFocus, queueLink, queueRoute } from './timelineLinks'
import type { TimelineText } from './timelineText'

const props = defineProps<{
  view: TimelineView
  mode: TimelineMode
  text: TimelineText
  resetTime: string
  nowMs: number
  selectedKey: string | null
  /** 从调度队列页跳来时要突出显示的队列。 */
  focusQueueId: string | null
  /** 只显示一天中的这段时间。 */
  hours: HourWindow
}>()
const emit = defineEmits<{ select: [block: TimelineBlock] }>()

const { t } = useI18n()
const K = 'core.scheduler.timeline.'
// 块的位置按整天算好，这里换算到所选时段；时段外的块不画，跨边界的由轨道裁掉。
const ticks = computed(() => axisTicks(props.hours))
const at = (left: number) => zoomLeft(left, props.hours)
const inside = (left: number | null) =>
  left === null || at(left) < 0 || at(left) > 100 ? null : at(left)
const resetAt = computed(() => inside(resetLeft(props.resetTime)))
const nowAt = computed(() => inside(props.view.nowLeft))
// 「现在」标签紧挨在刷新线右边时，刷新标签改写到线的左边，两个标签不叠在一起。
const resetFlip = computed(() => {
  if (resetAt.value === null || nowAt.value === null) return false
  const gap = nowAt.value - resetAt.value
  return gap >= 0 && gap < 12 && resetAt.value > 8
})
const visible = (span: { left: number; width: number }) =>
  at(span.left) < 100 && at(span.left) + zoomWidth(span.width, props.hours) > 0
const spanStyle = (span: { left: number; width: number }) => ({
  left: `${at(span.left)}%`,
  width: `${zoomWidth(span.width, props.hours)}%`,
})
const shownBlocks = (row: TimelineRow) => row.blocks.filter(visible)

// 无估计耗时的格块左右各留 GAP 像素空隙。
const GAP = 3
// 今天视图块下说明的起始高度，与样式表里块的底边一致。
const CAPTION_TOP = 56
function blockStyle(block: TimelineBlock) {
  const style: Record<string, string> = { '--block-color': block.color }
  const left = at(block.left)
  const width = zoomWidth(block.width, props.hours)
  if (block.cell) {
    style.left = `calc(${left}% + ${GAP}px)`
    style.width = `calc(${width}% - ${GAP * 2}px)`
  } else {
    style.left = `${left}%`
    style.width = `${width}%`
  }
  return style
}

// 今天视图块下的说明按宽度排进两条线，两条都放不下的不显示（悬停仍可看）。
// 宽度量内层：窄屏时内层有最小宽度并横向滚动；标签列宽与样式表的断点一致。
const inner = useTemplateRef<HTMLElement>('inner')
const { width: innerWidth } = useElementSize(inner)
const { width: windowWidth } = useWindowSize()
const textWidth = (value: string) =>
  [...value].reduce((sum, char) => sum + (char.charCodeAt(0) > 0x2e80 ? 11 : 6.4), 0)

interface Caption {
  key: string
  block: TimelineBlock
  text: string
  left: string
  flip: boolean
  lane: number
}

const lanesByRow = computed(() => {
  const label = windowWidth.value <= 760 ? 96 : 200
  const track = Math.max(innerWidth.value - label, 200)
  const result = new Map<string, { captions: Caption[]; twoLanes: boolean }>()
  if (props.mode !== 'today') return result
  for (const row of props.view.rows) {
    const ends = [-Infinity, -Infinity]
    const captions = shownBlocks(row)
      .sort((a, b) => a.left - b.left)
      .map(block => {
        const text = props.text.caption(block)
        const width = textWidth(text)
        // 左边被时段截掉的块，说明从时段起点写起。
        const left = Math.max(at(block.left), 0)
        const x = (left / 100) * track + (block.cell ? GAP : 0)
        const flip = x + width > track
        const from = flip ? x - width : x
        const lane = ends.findIndex(end => end + 8 <= from)
        if (lane >= 0) ends[lane] = from + width
        return {
          key: `${block.key}-caption`,
          block,
          text,
          left: block.cell ? `calc(${left}% + ${GAP}px)` : `${left}%`,
          flip,
          lane,
        }
      })
    result.set(row.key, { captions, twoLanes: captions.some(c => c.lane === 1) })
  }
  return result
})
const captionLanes = (row: TimelineRow) =>
  lanesByRow.value.get(row.key) ?? { captions: [], twoLanes: false }

// 焦点队列的行出现后滚到可见处；只看队列和行数，轮询刷新不会反复滚动。
watch(
  () => [props.focusQueueId, props.view.rows.some(row => row.queueId === props.focusQueueId)],
  async ([queueId, present]) => {
    if (!queueId || !present) return
    await nextTick()
    inner.value
      ?.querySelector('.timeline-row.is-focus')
      ?.scrollIntoView({ block: 'nearest', behavior: 'smooth' })
  },
  { immediate: true }
)

// 运行块在下方显示详情；计划块打开调度队列里对应的定时表或循环设置。
const router = useRouter()
function onBlockClick(block: TimelineBlock) {
  if (block.run) emit('select', block)
  else if (block.queueId) void router.push(queueRoute(block.queueId, planFocus(block.reason)))
}

function rowSubtitle(row: TimelineRow) {
  if (props.mode !== 'today') return ''
  const parts = [row.subtitle]
  if (row.timeSetCount) parts.push(t(`${K}timeSets`, { count: row.timeSetCount }))
  return parts.filter(Boolean).join(' · ')
}

function blockClass(block: TimelineBlock) {
  return [
    `kind-${block.kind}`,
    block.status ? `status-${block.status}` : '',
    {
      past: block.kind === 'plan' && block.past,
      estimated: block.estimated,
      cell: block.cell,
      [`miss miss-${block.miss}`]: Boolean(block.miss),
      selected: props.selectedKey === block.key,
      clickable: Boolean(block.run || block.queueId),
    },
  ]
}
</script>

<style scoped src="./timelineGrid.css"></style>
