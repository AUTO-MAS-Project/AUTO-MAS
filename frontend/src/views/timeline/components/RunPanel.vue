<template>
  <PageSurface
    ref="surface"
    padding="none"
    :scrollable="false"
    class="run-panel"
    :class="{ narrow: panel.narrow }"
    :aria-label="t('core.timeline.panel.title')"
  >
    <div v-if="panel.empty" class="run-empty">
      <p v-if="ctx.plan.value.queues.length">{{ t('core.timeline.panel.pickOne') }}</p>
      <NoData v-else :image-style="{ height: '80px' }" :description="false" />
    </div>
    <template v-else>
      <div class="run-head">
        <div ref="strip" class="run-tabs">
          <button
            v-for="tab in tabs"
            :key="tab.key"
            type="button"
            class="run-tab"
            :class="{ on: tab.on }"
            :title="`${tab.name} ${tab.tag}`"
            @click="openTab(tab)"
          >
            <RunIcon :script-id="tab.scriptId" :power="tab.power" />
            <b>{{ tab.name }}</b>
            <em v-if="tab.step">{{ tab.step }}</em>
            <a-tag :color="tab.color">{{ tab.tag }}</a-tag>
          </button>
        </div>
        <div class="run-actions">
          <a-button
            v-if="stopLabel"
            danger
            :loading="!!panel.run?.taskId && ctx.stopping.value.has(panel.run.taskId)"
            @click="stop"
          >
            <template #icon><StopOutlined /></template>{{ stopLabel }}
          </a-button>
          <template v-if="over && !panel.power">
            <a-button class="app-tonal-button" @click="navigateTo('/history')">
              <template #icon><HistoryOutlined /></template>
              {{ t('core.timeline.panel.history') }}
            </a-button>
            <a-button
              v-if="canStart"
              type="primary"
              :loading="starting"
              :disabled="nobody"
              :title="nobody ? t('core.timeline.toast.noUsers') : undefined"
              @click="start"
            >
              <template #icon><ReloadOutlined /></template>
              {{ startLabel || t('core.timeline.panel.again') }}
            </a-button>
          </template>
          <a-button
            v-if="panel.idle && panel.queue && (!panel.picking || panel.file)"
            class="app-tonal-button"
            @click="remove"
          >
            <template #icon><DeleteOutlined /></template>{{ t('core.timeline.panel.remove') }}
          </a-button>
          <a-button
            v-if="panel.idle && !panel.power && !panel.picking && canStart"
            type="primary"
            :loading="starting"
            :disabled="nobody"
            :title="nobody ? t('core.timeline.toast.noUsers') : undefined"
            @click="start"
          >
            <template #icon><CaretRightFilled /></template>
            {{ startLabel || t('core.timeline.panel.runNow') }}
          </a-button>
        </div>
      </div>

      <div class="run-body" :class="`show-${panel.pane}`">
        <div v-if="showPanes || panel.picking" class="run-panes">
          <OptionCapsule
            :value="panel.pane"
            :options="panes"
            size="small"
            @change="ctx.tab.value = $event as PanelTab"
          />
          <!-- 和「账号、设置」同一行靠右：换着点托管，它总在这里 -->
          <a-button
            v-if="panel.picking"
            type="primary"
            class="run-start"
            :disabled="!canStart || nobody"
            :loading="starting"
            @click="start"
          >
            <template #icon><CaretRightFilled /></template>{{ t('core.timeline.panel.start') }}
          </a-button>
        </div>
        <div v-show="panel.pane !== 'log'" class="run-side">
          <SettingPane
            v-if="panel.side === 'settings' && panel.queue"
            ref="settings"
            :panel="panel"
          />
          <AccountPane v-else :panel="panel" @plan="planIt" />
        </div>
        <div v-show="!panel.narrow || panel.pane === 'log'" class="run-log">
          <RunLog :panel="panel" />
        </div>
      </div>
    </template>
  </PageSurface>
</template>

<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { useElementSize } from '@vueuse/core'
import {
  CaretRightFilled,
  DeleteOutlined,
  HistoryOutlined,
  ReloadOutlined,
  StopOutlined,
} from '@ant-design/icons-vue'
import { OptionCapsule, PageSurface } from '@/components/ui'
import { navigateTo } from '@/router'
import { useTimelineContext, type PanelTab } from '../context'
import { addLane, insertItem } from '../model/edit'
import { FILE_LANE } from '../model/fileQueue'
import { enabledUsers, isBusy, isOver } from '../model/runRules'
import type { TimelineRun } from '../model/types'
import AccountPane from './AccountPane.vue'
import RunIcon from './RunIcon.vue'
import RunLog from './RunLog.vue'
import { busyTabs, idleNote, nextHalfHour, stateTag } from './runPanelModel'
import SettingPane from './SettingPane.vue'
import { useRemove } from './useRemove'
import { useRunPanel } from './useRunPanel'
import { useTimelineEdit } from './useTimelineEdit'
import { useTimelineWords } from './useTimelineWords'

/** 比这还窄，日志就和账号、设置轮着看 */
const NARROW = 660

const ctx = useTimelineContext()
const { t, words, say, targetName, powerName } = useTimelineWords()
const { edit, editContext } = useTimelineEdit()
const panel = useRunPanel()

const surface = ref<InstanceType<typeof PageSurface> | null>(null)
const { width } = useElementSize(surface)
watch(width, value => {
  // 切到别的页面时是 0，不当作变窄
  if (value) panel.narrow = value <= NARROW
})

// ---- 页签

interface TabView {
  key: string
  run: TimelineRun | null
  name: string
  step: string
  tag: string
  color?: string
  scriptId: string | null
  power: string | null
  on: boolean
}

const tabs = computed<TabView[]>(() => {
  const now = ctx.now.value
  const busy = busyTabs(ctx.live.value, ctx.runs.value, panel.run)
  const list = busy.map<TabView>(({ key, run, queueName, step, on }) => {
    const tag = stateTag(run, now, words)
    return {
      key,
      run,
      name: queueName || targetName(run),
      step,
      tag: say(tag.text),
      color: tag.color,
      scriptId: run.scriptId,
      power: run.power,
      on,
    }
  })
  if (panel.empty || busy.some(tab => tab.on)) return list
  const { run, file, power } = panel
  const scriptId = panel.script?.id ?? null
  const tag = run ? stateTag(run, now, words) : null
  const name = targetName({ scriptId, file, power })
  const text = say(tag?.text ?? idleNote(panel.queue, panel.waitBoot))
  return [
    ...list,
    {
      key: 'selected',
      run,
      name,
      step: '',
      tag: text,
      color: tag?.color,
      scriptId,
      power,
      on: true,
    },
  ]
})

function openTab(tab: TabView) {
  if (!tab.on && tab.run) ctx.selectRun(tab.run)
}

// 在跑的一多，页签一排放不下：选中的那个总要露全
const strip = ref<HTMLElement | null>(null)
const { width: stripWidth } = useElementSize(strip)
watch(
  () => [stripWidth.value, ...tabs.value.map(tab => tab.name + tab.tag + tab.on)].join(),
  async () => {
    await nextTick()
    const box = strip.value
    const on = box?.querySelector<HTMLElement>('.run-tab.on')
    if (!box || !on) return
    const end = on.offsetLeft + on.offsetWidth
    if (on.offsetLeft < box.scrollLeft) box.scrollLeft = on.offsetLeft
    else if (end > box.scrollLeft + box.clientWidth) box.scrollLeft = end - box.clientWidth
  },
  { immediate: true }
)

const showPanes = computed(() => panel.narrow || (panel.hasAccounts && panel.hasSettings))
const panes = computed(() => [
  ...(panel.hasAccounts
    ? [
        {
          value: 'accounts',
          label: t(
            panel.power || panel.file ? 'core.timeline.panel.status' : 'core.queue.accounts.column'
          ),
        },
      ]
    : []),
  ...(panel.hasSettings ? [{ value: 'settings', label: t('core.timeline.panel.settings') }] : []),
  ...(panel.narrow ? [{ value: 'log', label: t('core.scheduler.log.title') }] : []),
])

// ---- 停

const over = computed(() => !!panel.run && isOver(panel.run))
const stopLabel = computed(() => {
  const { run } = panel
  if (!run || !isBusy(run)) return ''
  // 队列里还没轮到的动作跟着队列停，已经在等、在倒计时的才单独取消
  if (run.power && run.state !== 'next') return t('core.common.cancel')
  if (run.waitingId)
    return t(run.trigger === 'manual' ? 'core.common.cancel' : 'core.timeline.panel.skipOnce')
  if (!run.taskId) return ''
  if (run.count > 1) return t('core.timeline.panel.stopQueue')
  return t(run.state === 'running' ? 'core.timeline.panel.stop' : 'core.timeline.panel.dropWait')
})
function stop() {
  const { run } = panel
  if (run?.power && run.state !== 'next') return ctx.setPowerOnce(null)
  if (run?.waitingId) return ctx.dropWaiting(run.waitingId)
  if (run?.taskId) return ctx.stop(run.taskId)
}

// ---- 跑

const enabled = computed(() => (panel.script ? enabledUsers(panel.script) : []))
const canStart = computed(() => {
  // 运行后脚本单独跑不了
  if (panel.file) return !!panel.item && panel.item.role !== 'after'
  return !!panel.script?.lane && enabled.value.length > 0
})

/** 脚本文件只能连着后面的一起跑，写明一共几项 */
const startLabel = computed(() => {
  const { file, item, queue } = panel
  const count = file && item && queue ? queue.items.length - queue.items.indexOf(item) : 1
  return count > 1 ? t('core.timeline.menu.runFrom', { count }) : ''
})

/** 点了跑哪几个账号，null = 全部。再跑一次还是那一次的那几个 */
const users = computed<string[] | null>(() => {
  const { run } = panel
  if (panel.picking) return ctx.picks.value
  if (!run || !isOver(run)) return panel.item?.users ?? null
  return enabled.value.every(id => run.users.includes(id)) ? null : run.users
})
/** 要跑的账号都停用、删掉了 */
const nobody = computed(
  () => !panel.file && !enabled.value.some(id => users.value?.includes(id) ?? true)
)
const starting = computed(() => {
  if (panel.file) return !!panel.item && ctx.isStarting(panel.item.id)
  return !!panel.script && ctx.isStarting(panel.script.id, users.value)
})
function start() {
  if (!panel.file) return panel.script && ctx.start(panel.script.id, users.value)
  return panel.item && ctx.startFrom(panel.item.id)
}

// ---- 排

const removing = useRemove(ctx, { t, targetName, powerName, editContext })
function remove() {
  const { queue, item, run } = panel
  if (!queue) return
  const nothing = { taskId: null, end: null, scriptId: null, file: null }
  removing.remove(
    run ?? {
      ...nothing,
      ...item,
      itemId: item?.id ?? null,
      queueId: queue.id,
      power: item ? null : queue.power,
    }
  )
}

const settings = ref<InstanceType<typeof SettingPane> | null>(null)

/** 没排的直接加一个时间，加完光标就在时间里。 */
async function planIt() {
  const { script, file } = panel
  const lane = file ? FILE_LANE : script?.lane
  if (!lane) return
  const row = ctx.addableLanes.value.find(entry => entry.id === lane)
  const users = ctx.picking.value && ctx.picks.value?.length ? [...ctx.picks.value] : null
  let itemId = ''
  edit((plan, context) => {
    const target = { kind: 'at' as const, lane, minute: nextHalfHour(context.now) }
    const placed = insertItem(
      row ? addLane(plan, row) : plan,
      { scriptId: script?.id ?? null, file, users },
      target,
      context
    )
    itemId = placed.itemIds[0] ?? ''
    return placed.plan
  })
  await nextTick()
  const run = ctx.runs.value.find(entry => entry.itemId === itemId)
  if (!run) return
  ctx.selectRun(run)
  ctx.revealCurrent()
  ctx.tab.value = 'settings'
  await nextTick()
  await settings.value?.focusTime()
}
</script>

<style scoped src="./runPanel.css"></style>
