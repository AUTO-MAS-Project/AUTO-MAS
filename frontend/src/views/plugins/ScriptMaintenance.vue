<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { onBeforeRouteLeave, onBeforeRouteUpdate } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { Service, TaskMode } from '@/api'
import { AppModal } from '@/components/ui'
import { requestUserUpdateStart, useTaskApi } from '@/composables/useTaskApi'
import { registerAcceptedTask, useTaskRuntimeState } from '@/composables/useTaskRuntimeState'
import { getAnalyticsScriptType } from '@/utils/analytics'

const props = defineProps<{
  scriptId: string
  targets: 'account' | 'script' | 'both'
  disabled: boolean
}>()
const { t } = useI18n()
const { stopTask } = useTaskApi()
const { tasks } = useTaskRuntimeState()
const open = ref(false)
const busy = ref(false)
const options = ref<{ label: string; value: string }[]>([])
const target = ref('')
const taskId = ref('')
const error = ref('')
const run = computed(() => tasks.value.get(taskId.value))
const active = computed(() => !!taskId.value && run.value?.phase !== 'completed')
let generation = 0

async function choose() {
  const current = ++generation
  open.value = true
  busy.value = true
  error.value = ''
  options.value = []
  target.value = ''
  taskId.value = ''
  try {
    if (props.targets !== 'script') {
      const response = await Service.getUserApiScriptsUserGetPost({ scriptId: props.scriptId })
      if (current !== generation) return
      if (response.code !== 200) throw new Error(response.message)
      options.value = response.index.flatMap(({ uid }) => {
        const account = response.data[uid]
        if (!account) return []
        const info = 'info' in account ? account.info : undefined
        if ((info?.enabled ?? account.Info?.Status) === false) return []
        return [{ value: uid, label: info?.name || account.Info?.Name || uid }]
      })
    }
    if (props.targets !== 'account') {
      options.value.push({ value: props.scriptId, label: t('core.edit.scriptConfiguration') })
    }
    target.value = options.value[0]?.value ?? ''
  } catch (e) {
    if (current === generation) error.value = e instanceof Error ? e.message : String(e)
  } finally {
    if (current === generation) busy.value = false
  }
}
async function start() {
  if (busy.value || taskId.value || props.disabled || !target.value) return
  error.value = ''
  busy.value = true
  try {
    const response = await requestUserUpdateStart(
      target.value,
      getAnalyticsScriptType(props.scriptId)
    )
    if (response.code !== 200 || !response.taskId) throw new Error(response.message)
    taskId.value = response.taskId
    registerAcceptedTask(response.taskId, TaskMode.SCRIPT_CONFIG)
  } catch (e) {
    error.value = e instanceof Error ? e.message : String(e)
  } finally {
    busy.value = false
  }
}
async function close() {
  if (busy.value) return false
  if (active.value) {
    busy.value = true
    try {
      await stopTask(taskId.value)
    } catch (e) {
      error.value = e instanceof Error ? e.message : String(e)
      return false
    } finally {
      busy.value = false
    }
  }
  open.value = false
  taskId.value = ''
  return true
}
onBeforeRouteLeave(close)
onBeforeRouteUpdate((to, from) => to.params.scriptId === from.params.scriptId || close())
watch(
  () => props.scriptId,
  () => {
    ++generation
    open.value = false
    taskId.value = ''
    busy.value = false
  }
)
onBeforeUnmount(() => {
  ++generation
})
</script>
<template>
  <a-button :disabled="disabled || busy" @click="choose">{{
    t('core.edit.checkUpdates')
  }}</a-button>
  <AppModal :open="open" :title="t('core.edit.checkUpdates')" footer="none" @cancel="close">
    <a-space direction="vertical" style="width: 100%">
      <a-select
        v-model:value="target"
        :options="options"
        :disabled="busy || !!taskId"
        style="width: 100%"
      />
      <a-alert v-if="error || run?.error" type="error" :message="error || run?.error" show-icon />
      <pre v-if="run?.log" class="maintenance-log">{{ run.log }}</pre>
      <p v-if="run?.result">{{ run.result }}</p>
      <a-button
        v-if="!taskId"
        type="primary"
        :loading="busy"
        :disabled="disabled || !target"
        @click="start"
        >{{ t('core.edit.checkUpdates') }}</a-button
      >
      <a-button v-if="active" :loading="busy" @click="close">{{
        t('core.scheduler.control.stop')
      }}</a-button>
    </a-space>
  </AppModal>
</template>
<style scoped>
.maintenance-log {
  max-height: 45vh;
  overflow: auto;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
</style>
