<template>
  <div class="clip-settings">
    <div v-if="!item" class="set-row">
      <span class="set-key">{{ t('core.timeline.set.powerKind') }}</span>
      <a-select
        class="set-select"
        :value="queue.power"
        :options="actionOptions"
        :dropdown-match-select-width="false"
        :aria-label="t('core.timeline.set.powerKind')"
        @change="settings.chooseEnd"
      />
    </div>
    <p v-if="panel.sealed && panel.run && panel.run.waitingId === null" class="sealed">
      <LockOutlined />
      {{ t('core.timeline.set.sealed', { time: words.time(panel.run.occurrence) }) }}
    </p>

    <template v-if="item">
      <div class="set-row">
        <span class="set-key">{{ t('core.timeline.set.loop') }}</span>
        <OptionCapsule
          size="small"
          :value="mode"
          :options="settings.modes.value"
          :aria-label="t('core.timeline.set.loop')"
          @change="settings.setMode($event as RunMode)"
        />
      </div>
      <div v-if="mode === 'loop'" ref="everyRow" class="set-row">
        <span class="set-key"></span>
        <i18n-t keypath="core.timeline.block.every" tag="span" class="sentence" scope="global">
          <template #n>
            <DraftInput
              :value="String(queue.loop?.every ?? '')"
              :label="t('core.timeline.set.interval')"
              @commit="settings.setEvery"
            />
          </template>
        </i18n-t>
      </div>
      <div v-if="mode === 'loop'" class="set-row">
        <span class="set-key"></span>
        <OptionCapsule
          size="small"
          :value="queue.loop?.anchor ?? 'start'"
          :options="settings.anchors.value"
          :aria-label="t('core.queue.cycle.anchor')"
          @change="settings.setAnchor($event as TimelineLoop['anchor'])"
        />
      </div>
    </template>

    <div v-if="settings.hasExtra.value && slot && slot.id === run.slotId" class="set-row">
      <span class="set-key">{{ t('core.timeline.set.startTime') }}</span>
      <DraftInput
        :value="words.time(slot.minute)"
        :label="t('core.timeline.set.startTime')"
        :width="68"
        @commit="text => settings.setTimes(slot!.id, text)"
      />
    </div>
    <div ref="startRow" class="set-row">
      <span class="set-key">{{ t(startKey) }}</span>
      <i18n-t
        v-if="before"
        keypath="core.timeline.set.afterGap"
        tag="span"
        class="sentence"
        scope="global"
      >
        <template #name>
          <b class="ellipsis" :title="targetName(before)">{{ targetName(before) }}</b>
        </template>
        <template #n>
          <DraftInput
            :value="String(gap)"
            :label="t('core.timeline.set.gapMinutes')"
            @commit="commitGap"
          />
        </template>
      </i18n-t>
      <span v-else-if="!item && lastItem" class="ellipsis">{{
        t('core.timeline.set.afterItem', { name: targetName(lastItem) })
      }}</span>
      <DraftInput
        v-else-if="slot"
        :value="words.time(slot.minute)"
        :label="t('core.timeline.set.startTime')"
        :width="68"
        @commit="text => settings.setTimes(slot!.id, text)"
      />
      <DraftInput
        v-else-if="mode === 'loop'"
        :value="nextCycle === null ? '' : words.time(nextCycle)"
        :label="t('core.timeline.panel.fact.next')"
        :width="68"
        @commit="settings.setNext"
      />
      <span v-else>{{ t('core.timeline.set.startup') }}</span>
    </div>
    <div v-if="!item?.file" class="set-row">
      <span class="set-key">{{
        t(item ? 'core.timeline.panel.fact.estimate' : 'core.timeline.set.delay')
      }}</span>
      <DraftInput
        v-if="item"
        :value="String(settings.estimate.value)"
        :label="t('core.timeline.panel.fact.estimate')"
        @commit="settings.setMinutes"
      />
      <DraftInput
        v-else
        :value="String(queue.powerDelay)"
        :label="t('core.timeline.set.delay')"
        @commit="settings.setDelay"
      />
      <span>{{ t('core.timeline.set.minutes') }}</span>
    </div>
    <div v-if="item" class="set-row">
      <span class="set-key">{{ t('core.timeline.set.end') }}</span>
      <a-select
        class="set-select"
        :value="queue.power ?? PowerSignal.NO_ACTION"
        :options="settings.powers.value"
        :dropdown-match-select-width="false"
        :aria-label="t('core.timeline.set.end')"
        @change="settings.chooseEnd"
      />
      <span v-if="queue.items.length > 1" class="hint" :title="t('core.timeline.set.endHint')">{{
        t('core.timeline.set.endHint')
      }}</span>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onMounted, ref } from 'vue'
import { LockOutlined } from '@ant-design/icons-vue'
import { PowerSignal } from '@/api'
import { OptionCapsule } from '@/components/ui'
import { gapOf, previousItem, setGap } from '../model/edit'
import { leadOf } from '../model/fileQueue'
import type { TimelineLoop, TimelineRun } from '../model/types'
import DraftInput from './DraftInput.vue'
import { useItemSettings } from './useItemSettings'
import type { RunMode } from './useItemSettings'
import type { RunPanelState } from './useRunPanel'
import { useTimelineWords } from './useTimelineWords'

/** focusLink = 点两块之间的「每 120 分钟」「隔 5 分钟」打开的 */
const props = defineProps<{ panel: RunPanelState; run: TimelineRun; focusLink: boolean }>()

const { t, words, targetName } = useTimelineWords()
const settings = useItemSettings(props.panel)
const { ctx, edit, queue, item, mode, nextCycle } = settings

/** 代表整条的那一块，前面粘着脚本文件的，说的是整条什么时候开始 */
const first = computed(() => {
  if (!item.value) return null
  return leadOf(queue.value.items) === item.value ? queue.value.items[0] : item.value
})
const before = computed(() => first.value && previousItem(ctx.plan.value, first.value.id))
const gap = computed(() => (first.value && gapOf(ctx.plan.value, first.value.id)) ?? 0)
function commitGap(text: string) {
  const minutes = Number(text.trim())
  const target = first.value
  if (!target || !text.trim() || !Number.isInteger(minutes) || minutes < 0) return
  edit((plan, context) => setGap(plan, target.id, minutes, context), 'gap')
}

/** 定时来的改那一个时间，循环来的改下次 */
const slot = computed(() => {
  const { trigger, slotId } = props.run
  if (trigger === 'cycle') return null
  const slots = settings.slots.value
  return slots.find(({ id }) => id === slotId) ?? slots[0] ?? null
})
const lastItem = computed(() => queue.value.items.at(-1))
const startKey = computed(() =>
  mode.value === 'loop' && !slot.value && !before.value
    ? 'core.timeline.panel.fact.next'
    : 'core.timeline.set.start'
)
const actionOptions = computed(() =>
  settings.powers.value.filter(({ value }) => value !== PowerSignal.NO_ACTION)
)

const everyRow = ref<HTMLElement | null>(null)
const startRow = ref<HTMLElement | null>(null)
onMounted(async () => {
  if (!props.focusLink) return
  await nextTick()
  const input = (everyRow.value ?? startRow.value)?.querySelector('input')
  input?.focus()
  input?.select()
})
</script>

<style scoped src="./setRow.css"></style>

<style scoped>
.clip-settings {
  --set-row-height: 36px;
  --set-key-width: 50px;

  padding: 5px 9px 7px;
}

/* 有的语言写得长：空着就撑开，旁边有说明时说明让 */
.set-select {
  flex: 1 0 104px;
  min-width: 104px;
  max-width: 176px;
}

.sentence {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}

.ellipsis {
  font-weight: 600;
}
</style>
