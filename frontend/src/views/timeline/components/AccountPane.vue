<template>
  <div class="account-pane">
    <p v-if="reason" class="wait-reason">
      <HourglassOutlined /><span>{{ reason }}</span>
    </p>

    <template v-if="panel.picking && script">
      <template v-if="script.users.length > 1">
        <label v-if="script.users.length > SELECT_ALL_FROM" class="account-row pick all">
          <a-checkbox
            :checked="ctx.picks.value === null"
            :indeterminate="!!ctx.picks.value?.length"
            @change="ctx.picks.value = ctx.picks.value === null ? [] : null"
          />
          <b>{{ t('core.scheduler.scope.all') }}</b>
        </label>
        <label
          v-for="user in script.users"
          :key="user.id"
          class="account-row pick"
          :class="{ off: !user.enabled }"
        >
          <a-checkbox
            :checked="user.enabled && (ctx.picks.value?.includes(user.id) ?? true)"
            :disabled="!user.enabled"
            @change="toggle(user.id)"
          />
          <b>{{ user.name }}</b>
          <span v-if="!user.enabled">{{ t('core.queue.accounts.disabled') }}</span>
        </label>
      </template>
      <div
        v-for="user in script.users.length === 1 ? script.users : []"
        :key="user.id"
        class="account-row"
        :class="{ off: !user.enabled }"
      >
        <b>{{ user.name }}</b>
        <span v-if="!user.enabled">{{ t('core.queue.accounts.disabled') }}</span>
      </div>
    </template>

    <template v-for="entry in round" v-else :key="entry.run.key">
      <button
        v-if="round.length > 1"
        type="button"
        class="round-row"
        :class="{ on: entry.on }"
        @click="ctx.selectRun(entry.run)"
      >
        <RunIcon :script-id="entry.run.scriptId" :power="entry.run.power" />
        <b>{{ targetName(entry.run) }}</b>
        <span>{{ entry.length }}</span>
        <a-tag :color="entry.tag.color">{{ say(entry.tag.text) }}</a-tag>
      </button>
      <template v-if="entry.on">
        <div
          v-for="account in accounts"
          :key="account.id"
          class="account-row"
          :class="{ inner: round.length > 1 }"
        >
          <b>{{ account.name }}</b>
          <span v-if="account.minutes !== null">{{ words.length(account.minutes) }}</span>
          <a-tag v-if="account.tag" :color="account.tag.color">{{ say(account.tag.text) }}</a-tag>
        </div>
      </template>
    </template>

    <dl class="run-facts" :class="{ compact: panel.picking && facts.length < 4 }">
      <div v-for="entry in facts" :key="entry.label.key">
        <dt>{{ say(entry.label) }}</dt>
        <dd :title="say(entry.value)">
          <i v-if="entry.lane" class="lane-dot" :style="{ background: laneColor(entry.lane) }"></i>
          <span>{{ say(entry.value) }}</span>
        </dd>
      </div>
      <div v-if="canPlan">
        <dt>{{ t('core.timeline.panel.fact.next') }}</dt>
        <dd>
          <a-button
            type="link"
            size="small"
            class="plan-button"
            :disabled="ctx.picks.value?.length === 0"
            @click="emit('plan')"
          >
            <template #icon><PlusOutlined /></template>{{ t('core.timeline.panel.addTime') }}
          </a-button>
        </dd>
      </div>
    </dl>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { HourglassOutlined, PlusOutlined } from '@ant-design/icons-vue'
import { useTimelineContext } from '../context'
import { previousItem } from '../model/edit'
import { isOver } from '../model/runRules'
import { useLaneColor } from '../useLaneViews'
import RunIcon from './RunIcon.vue'
import {
  accountRows,
  fileFacts,
  idleNote,
  pickFacts,
  roundOf,
  runFacts,
  stateTag,
  togglePick,
  waitReason,
} from './runPanelModel'
import type { AccountRow } from './runPanelModel'
import type { RunPanelState } from './useRunPanel'
import { useTimelineWords } from './useTimelineWords'

/** 多于这么多个账号才有全选 */
const SELECT_ALL_FROM = 6

const props = defineProps<{ panel: RunPanelState }>()
const emit = defineEmits<{ plan: [] }>()

const ctx = useTimelineContext()
const { t, words, say, targetName } = useTimelineWords()
const laneColor = useLaneColor()

const script = computed(() => props.panel.script)
const canPlan = computed(
  () => props.panel.loose || (!props.panel.queue && !!script.value?.lane && props.panel.idle)
)

const reason = computed(() => {
  const why = !props.panel.picking && props.panel.run && waitReason(props.panel.run, words)
  return why ? say(why) : ''
})

const round = computed(() => {
  const current = props.panel.run
  if (!current) return []
  // 和块上用同一个「现在」，写的分钟数才一样
  const now = ctx.beat.value
  return roundOf(current, ctx.runs.value).map(run => {
    const began = run.start !== null && run.state !== 'skipped'
    const end = isOver(run) ? run.end : now
    const ran = began && (isOver(run) || run.state === 'running') && end !== null
    return {
      run,
      on: run.key === current.key,
      tag: stateTag(run, now, words),
      length: ran ? words.length(end - run.start!) : '',
    }
  })
})

const accounts = computed<AccountRow[]>(() => {
  const run = props.panel.run
  if (!run || run.power !== null || run.file) return []
  return accountRows(run, script.value, ctx.beat.value)
})

function toggle(userId: string) {
  if (script.value) ctx.picks.value = togglePick(ctx.picks.value, userId, script.value)
}

const follow = computed(() => {
  const queue = props.panel.queue
  const front = queue?.follow && previousItem(ctx.plan.value, queue.items[0]?.id ?? '')
  return front ? { name: targetName(front), minutes: queue.follow!.minutes } : null
})

const facts = computed(() => {
  const { run, item, queue, picking } = props.panel
  if (script.value && (picking || !run)) {
    const next = run
      ? words.when(run.start ?? run.due)
      : queue
        ? idleNote(queue, props.panel.waitBoot)
        : null
    return pickFacts(script.value, picking ? ctx.picks.value : null, next, words)
  }
  if (!run) {
    const estimate = ctx.files.value.find(({ path }) => path === item?.file)?.estimate ?? null
    return item?.file ? fileFacts(item, estimate, words) : []
  }
  const estimated = run.file !== null || run.power !== null || script.value?.estimate != null
  return runFacts(
    run,
    { now: ctx.now.value, queue, follow: follow.value, runs: ctx.runs.value, estimated },
    words
  )
})
</script>

<style scoped src="./accountPane.css"></style>
<style scoped src="./laneDot.css"></style>
