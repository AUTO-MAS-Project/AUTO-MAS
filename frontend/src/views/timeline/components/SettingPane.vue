<template>
  <form ref="form" class="setting-pane" @submit.prevent>
    <p v-if="panel.sealed && panel.run" class="sealed">
      <LockOutlined />{{ t('core.timeline.set.sealed', { time: clockText(panel.run.occurrence) }) }}
    </p>

    <template v-if="item">
      <div v-if="item.file" class="set-row">
        <span class="set-key">{{ t('core.timeline.panel.fact.file') }}</span>
        <b class="ellipsis path" :title="item.file"
          ><bdi>{{ item.file }}</bdi></b
        >
        <a-button type="link" size="small" class="link" @click="changeFile">
          {{ t('core.timeline.set.changeFile') }}
        </a-button>
      </div>
      <div v-if="!isGlued && !queue.follow" class="set-row">
        <span class="set-key">{{ t('core.timeline.set.loop') }}</span>
        <OptionCapsule
          :value="mode"
          :options="modes"
          size="small"
          :aria-label="t('core.timeline.set.loop')"
          @change="setMode($event as RunMode)"
        />
      </div>
      <template v-if="queue.loop && !isGlued">
        <div class="set-row">
          <span class="set-key"></span><span>{{ t('core.timeline.set.every') }}</span>
          <DraftInput
            :value="String(queue.loop.every)"
            :label="t('core.queue.triggers.interval')"
            @commit="setEvery"
          />
          <span>{{ t('core.timeline.set.everyUnit') }}</span>
        </div>
        <div class="set-row">
          <span class="set-key"></span>
          <a-select
            :value="queue.loop.anchor"
            class="set-select anchor"
            :options="anchors"
            :dropdown-match-select-width="false"
            :aria-label="t('core.queue.cycle.anchor')"
            @change="setAnchor($event as TimelineLoop['anchor'])"
          />
        </div>
        <p v-if="pilesUp" class="warn"><WarningOutlined />{{ t('core.timeline.set.pilesUp') }}</p>
        <div class="set-row">
          <span class="set-key">{{ t('core.timeline.panel.fact.next') }}</span>
          <DraftInput
            :value="nextCycle === null ? '' : clockText(nextCycle)"
            :label="t('core.queue.cycle.nextRun')"
            :width="72"
            @commit="setNext"
          />
        </div>
      </template>

      <div v-if="queue.items.length > 1 && !isGlued" class="set-row">
        <span class="set-key">{{ t('core.timeline.set.queue') }}</span>
        <DraftInput
          :value="queue.name"
          :label="t('core.timeline.set.queueName')"
          :width="130"
          class="queue-name"
          @commit="text => edit((plan, context) => setName(plan, queue.id, text, context))"
        />
        <span class="hint">{{
          t('core.timeline.set.itemCount', { count: queue.items.length })
        }}</span>
      </div>

      <div class="set-row">
        <span class="set-key">{{ t('core.timeline.set.start') }}</span>
        <span v-if="ahead" class="ellipsis">{{
          t('core.timeline.drag.before', { name: targetName(ahead) })
        }}</span>
        <OptionCapsule
          v-else
          :value="hasTriggers ? 'at' : 'after'"
          :options="startKinds"
          size="small"
          :aria-label="t('core.timeline.set.start')"
          @change="setStart($event as 'at' | 'after')"
        />
      </div>
    </template>
    <template v-else>
      <div class="set-row">
        <span class="set-key">{{ t('core.timeline.set.powerKind') }}</span>
        <a-select
          :value="queue.power"
          class="set-select"
          :options="actions"
          :dropdown-match-select-width="false"
          :aria-label="t('core.timeline.set.powerKind')"
          @change="chooseEnd($event as PowerSignal)"
        />
      </div>
      <div v-if="queue.items.length" class="set-row">
        <span class="set-key">{{ t('core.timeline.set.start') }}</span>
        <span class="ellipsis">{{
          t('core.timeline.set.afterItem', { name: targetName(queue.items.at(-1)!) })
        }}</span>
      </div>
    </template>

    <div v-if="before" class="set-row">
      <span class="set-key"></span>
      <a-select
        :value="before.id"
        class="set-select join"
        :options="targets.map(entry => ({ value: entry.id, label: targetName(entry) }))"
        :dropdown-match-select-width="false"
        :aria-label="t('core.timeline.set.joinWho')"
        @change="joinTo($event as string)"
      />
    </div>
    <div v-if="gap !== null" class="set-row">
      <span class="set-key"></span>
      <span>{{ t('core.timeline.set.gap') }}</span>
      <DraftInput :value="String(gap)" :label="t('core.timeline.set.gap')" @commit="setGapTo" />
      <span>{{ t('core.queue.cycle.minuteUnit') }}</span>
    </div>
    <template v-if="item ? hasTriggers || hasExtra : !queue.items.length">
      <!-- 不用 id 认：存好以后 id 会换，输入框跟着重建，光标和没打完的字就没了 -->
      <div v-for="(slot, i) in slots" :key="i" class="set-row slot-row">
        <span class="set-key">{{ slotKey && !i ? t(slotKey) : '' }}</span>
        <DraftInput
          :value="clockText(slot.minute)"
          :label="t('core.timeline.set.startTime')"
          :title="t('core.timeline.set.timesHint')"
          :width="88"
          @commit="text => setTimes(slot.id, text)"
        />
        <SlotDays
          :time="slot"
          :item-days="queue.items.length === 1 ? item?.days : undefined"
          :kept="onlyTrigger && keptAfterOnce"
          @days="days => edit(plan => setSlotDays(plan, queue.id, slot.id, days))"
          @day="day => setOnce(slot.id, day)"
        />
        <a-button
          type="text"
          size="small"
          class="drop"
          :disabled="onlyTrigger"
          :aria-label="t('core.timeline.set.dropTime')"
          @click="edit(plan => removeSlot(plan, queue.id, slot.id))"
        >
          <template #icon><CloseOutlined /></template>
        </a-button>
      </div>
      <div v-if="queue.startup !== 'Never'" class="set-row">
        <span class="set-key"></span><span>{{ t('core.timeline.set.startup') }}</span>
        <a-select
          :value="queue.startup"
          class="set-select"
          :options="startups"
          :dropdown-match-select-width="false"
          :aria-label="t('core.queue.runOnStart')"
          @change="chooseStartup($event as StartupMode)"
        />
        <a-button
          type="text"
          size="small"
          class="drop"
          :disabled="onlyTrigger"
          :aria-label="t('core.timeline.set.dropTime')"
          @click="edit(plan => setStartup(plan, queue.id, 'Never'))"
        >
          <template #icon><CloseOutlined /></template>
        </a-button>
      </div>
      <!-- 接在后面的只剩原来就有的那几个，再加就不接了 -->
      <div v-if="!hasExtra" class="set-row add-row">
        <span class="set-key"></span>
        <a-button type="link" size="small" class="link" @click="addTimeAndFocus">
          <template #icon><PlusOutlined /></template>{{ t('core.timeline.panel.addTime') }}
        </a-button>
        <a-button
          v-if="item && queue.startup === 'Never'"
          type="link"
          size="small"
          class="link"
          @click="edit(plan => setStartup(plan, queue.id, 'DailyFirst'))"
        >
          {{ t('core.timeline.set.addStartup') }}
        </a-button>
      </div>
    </template>

    <div v-if="item?.file" class="set-row">
      <span class="set-key">{{ t('core.timeline.panel.fact.estimate') }}</span>
      <span>{{ t('core.timeline.panel.length.minutes', { minutes: estimate }) }}</span>
      <span class="hint">{{ t('core.timeline.set.fileLimit') }}</span>
    </div>
    <template v-if="item && !isGlued">
      <div class="set-row">
        <span class="set-key">{{ t('core.timeline.set.end') }}</span>
        <a-select
          :value="queue.power ?? PowerSignal.NO_ACTION"
          class="set-select"
          :options="powers"
          :dropdown-match-select-width="false"
          :aria-label="t('core.timeline.set.end')"
          @change="chooseEnd($event as PowerSignal)"
        />
        <span v-if="queue.items.length > 1" class="hint">{{ t('core.timeline.set.endHint') }}</span>
      </div>
    </template>
    <template v-if="item && !item.file">
      <p v-if="queue.items.length > 1" class="only">
        {{ t('core.timeline.set.onlyItem', { name: targetName(item) }) }}
      </p>
      <div class="set-row">
        <span class="set-key">{{ t('core.timeline.panel.fact.estimate') }}</span>
        <DraftInput
          :value="String(estimate)"
          :label="t('core.timeline.panel.fact.estimate')"
          @commit="setMinutes"
        />
        <span>{{ t('core.queue.cycle.minuteUnit') }}</span>
        <a-button
          v-if="item.estimate !== null && fromHistory !== null && item.estimate !== fromHistory"
          type="link"
          size="small"
          class="link"
          @click="edit(plan => setEstimate(plan, item!.id, null))"
        >
          {{ t('core.timeline.set.useHistory', { minutes: fromHistory }) }}
        </a-button>
        <span v-else-if="item.estimate === null" class="hint">{{
          t(fromHistory === null ? 'core.timeline.panel.neverRan' : 'core.timeline.set.median')
        }}</span>
      </div>
      <div class="set-row">
        <span class="set-key">{{ t('core.timeline.panel.fact.lane') }}</span>
        <span v-if="locked" class="locked" :title="t('core.timeline.set.laneLocked')">
          <LockOutlined />{{ laneName(item.lane) }}
        </span>
        <a-select
          v-else
          :value="item.lane"
          class="set-select lane"
          :options="lanes"
          :dropdown-match-select-width="false"
          :aria-label="t('core.timeline.panel.fact.lane')"
          @change="setLane($event as string)"
        />
      </div>
      <div v-if="needDays" class="set-row">
        <span class="set-key">{{ t('core.timeline.set.weekdays') }}</span>
        <WeekdayButtons
          :days="item.days"
          @change="days => edit(plan => setDays(plan, item!.id, days))"
        />
      </div>
      <div v-if="panel.script && panel.script.users.length > 1" class="set-row wrap">
        <span class="set-key">{{ t('core.queue.accounts.column') }}</span>
        <button
          v-for="user in panel.script.users"
          :key="user.id"
          type="button"
          class="user-chip"
          :class="{ on: userOn(user.id) }"
          :disabled="!choosable.includes(user.id)"
          :title="user.enabled ? undefined : t('core.queue.accounts.disabled')"
          :aria-pressed="userOn(user.id)"
          @click="toggleUser(user.id)"
        >
          {{ user.name }}
        </button>
      </div>
    </template>
    <div v-if="!item" class="set-row">
      <span class="set-key">{{ t('core.timeline.set.delay') }}</span>
      <DraftInput
        :value="String(queue.powerDelay)"
        :label="t('core.queue.afterDoneDelay')"
        @commit="setDelay"
      />
      <span>{{ t('core.queue.cycle.minuteUnit') }}</span>
    </div>
  </form>
</template>

<script setup lang="ts">
import { computed, nextTick, ref } from 'vue'
import { CloseOutlined, LockOutlined, PlusOutlined, WarningOutlined } from '@ant-design/icons-vue'
import { PowerSignal } from '@/api'
import { OptionCapsule } from '@/components/ui'
import {
  removeSlot,
  setDays,
  setEstimate,
  setFile,
  setName,
  setSlotDays,
  setStartup,
} from '../model/edit'
import { triggerCount } from '../model/editBase'
import type { StartupMode, TimelineLoop } from '../model/types'
import DraftInput from './DraftInput.vue'
import SlotDays from './SlotDays.vue'
import { useItemSettings, type RunMode } from './useItemSettings'
import type { RunPanelState } from './useRunPanel'
import { useScriptFile } from './useScriptFile'
import { clockText, useTimelineWords } from './useTimelineWords'
import WeekdayButtons from './WeekdayButtons.vue'

/** 一块的设置：先是整条队列的，再是只管这一项的；粘着的脚本文件、完成后的动作只有几行。 */
const props = defineProps<{ panel: RunPanelState }>()

const { t, laneName, targetName } = useTimelineWords()
const { pickScriptFile } = useScriptFile()
const {
  edit,
  queue,
  item,
  hasTriggers,
  hasExtra,
  isGlued,
  ahead,
  slots,
  mode,
  modes,
  anchors,
  pilesUp,
  nextCycle,
  setAnchor,
  setMode,
  setEvery,
  setNext,
  targets,
  before,
  gap,
  setGapTo,
  suggested,
  joinTo,
  setStart,
  setTimes,
  addTime,
  setOnce,
  keptAfterOnce,
  powers,
  chooseEnd,
  setDelay,
  fromHistory,
  estimate,
  setMinutes,
  lanes,
  locked,
  setLane,
  needDays,
  choosable,
  userOn,
  toggleUser,
} = useItemSettings(props.panel)

const form = ref<HTMLElement | null>(null)

const actions = computed(() => powers.value.filter(entry => entry.value !== PowerSignal.NO_ACTION))
const chooseStartup = (startup: StartupMode) =>
  edit(plan => setStartup(plan, queue.value.id, startup))

const startKinds = computed(() => [
  { value: 'at', label: t('core.timeline.set.startAt') },
  {
    value: 'after',
    label: t('core.timeline.set.startAfter'),
    disabled: hasTriggers.value && !suggested.value,
  },
])
const startups = computed(() => [
  { value: 'DailyFirst', label: t('core.timeline.set.startupDaily') },
  { value: 'Always', label: t('core.timeline.set.startupAlways') },
])

/** 最后一个开始时间去不掉，不然这一块就从时间轴上消失了 */
const onlyTrigger = computed(
  () => triggerCount(queue.value) < 2 && !queue.value.loop && !queue.value.follow
)
/** 上面已经写了「开始」的不再写 */
const slotKey = computed(() => {
  if (hasExtra.value) return 'core.timeline.set.startTime'
  return item.value ? '' : 'core.timeline.set.start'
})

async function changeFile() {
  const target = item.value
  const path = await pickScriptFile()
  if (path && target) edit((plan, context) => setFile(plan, target.id, path, context))
}

/** 光标放进最后一个开始时间，选中里面的字，直接打。 */
async function focusTime() {
  await nextTick()
  const input = [...(form.value?.querySelectorAll<HTMLInputElement>('.slot-row input') ?? [])].at(
    -1
  )
  input?.focus()
  input?.select()
}
function addTimeAndFocus() {
  addTime()
  void focusTime()
}

defineExpose({ focusTime })
</script>

<style scoped src="./setRow.css"></style>
<style scoped src="./settingPane.css"></style>
