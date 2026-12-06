<template>
  <section class="timeline-panel timeline-stats-table">
    <header class="panel-head">
      <b class="panel-title">{{ t(`${K}statsTitle`) }}</b>
      <span class="panel-hint">{{ t(`${K}statsHint`) }}</span>
    </header>
    <div class="stats-scroll">
      <table>
        <thead>
          <tr>
            <th>{{ t(`${K}statsQueue`) }}</th>
            <th>{{ t(`${K}statsPlanned`) }}</th>
            <th>{{ t(`${K}statsRuns`) }}</th>
            <th>{{ t(`${K}statsSuccessRate`) }}</th>
            <th>{{ t(`${K}statsMedian`) }}</th>
            <th>{{ t(`${K}statsLongest`) }}</th>
            <th>{{ t(`${K}statsAvgLate`) }}</th>
            <th>{{ t(`${K}statsMissed`) }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="stat in stats" :key="stat.queueId">
            <td class="queue-cell">
              <i class="queue-dot" :style="{ background: stat.color }" />{{ stat.name }}
            </td>
            <td>{{ stat.planned }}</td>
            <td>{{ stat.runs }}</td>
            <td :class="{ bad: rate(stat) !== null && rate(stat)! < 80 }">
              {{ rate(stat) === null ? '—' : `${rate(stat)}%` }}
            </td>
            <td>{{ stat.medianMs === null ? '—' : text.duration(stat.medianMs) }}</td>
            <td>{{ stat.longestMs === null ? '—' : text.duration(stat.longestMs) }}</td>
            <td :class="{ warn: (stat.avgLateMinutes ?? 0) >= LATE_MINUTES }">
              {{
                stat.avgLateMinutes === null
                  ? '—'
                  : t(`${K}durationM`, { minutes: stat.avgLateMinutes })
              }}
            </td>
            <td :class="{ bad: stat.missed > 0 }">{{ stat.missed }}</td>
          </tr>
        </tbody>
      </table>
    </div>
  </section>
</template>

<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import { LATE_MINUTES, type QueueStat } from './scheduleTimeline'
import type { TimelineText } from './timelineText'

defineProps<{
  stats: QueueStat[]
  text: TimelineText
}>()

const { t } = useI18n()
const K = 'core.scheduler.timeline.'

/** 成功率只算已结束的运行；没有结束的运行时显示「—」。 */
function rate(stat: QueueStat): number | null {
  const done = stat.success + stat.failed
  return done ? Math.round((stat.success / done) * 100) : null
}
</script>

<style scoped src="./timelinePanels.css"></style>
<style scoped>
.timeline-stats-table {
  margin-top: 12px;
}

.stats-scroll {
  overflow-x: auto;
}

table {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
  white-space: nowrap;
}

th,
td {
  padding: 7px 10px;
  text-align: right;
  border-bottom: 1px solid var(--ant-color-border-secondary);
}

th:first-child,
td:first-child {
  text-align: left;
}

th {
  font-weight: 500;
  font-size: 12px;
  color: var(--ant-color-text-secondary);
}

tbody tr:last-child td {
  border-bottom: none;
}

.queue-cell {
  font-weight: 600;
  color: var(--ant-color-text);
}

.queue-dot {
  display: inline-block;
  width: 8px;
  height: 8px;
  margin-right: 8px;
  border-radius: 50%;
}

.bad {
  color: #cf1322;
  font-weight: 600;
}

.warn {
  color: #d46b08;
}
</style>
