<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { AppModal } from '@/components/ui'
import { fetchTaskScope, fetchTaskTargets } from '@/composables/useTaskOptions'
import { reconcileScope, scopeRequest, type TaskScopeDraft } from '@/composables/taskSelection'
import SchedulerRunScope from '@/views/scheduler/SchedulerRunScope.vue'
import type { DesktopSessionRequest } from '../../../../electron/services/desktopSessionProtocol'

const props = defineProps<{ ids: string[]; submitting?: boolean }>()
const emit = defineEmits<{
  cancel: []
  start: [scopes: NonNullable<DesktopSessionRequest['accountScopes']>]
}>()
const { t } = useI18n()
const rows = ref<{ name: string; scope: TaskScopeDraft }[]>([])
const error = ref('')
const loading = ref(false)
async function load() {
  loading.value = true
  error.value = ''
  try {
    const targets = await fetchTaskTargets()
    const previous = new Map(rows.value.map(row => [row.scope.uid, row.scope]))
    rows.value = await Promise.all(
      props.ids.map(async id => {
        const target = targets.find(item => item.value === id)
        if (!target) throw new Error(t('core.scheduler.scope.targetMissing'))
        return {
          name: target.name,
          scope: reconcileScope(await fetchTaskScope(target, targets), previous.get(id)),
        }
      })
    )
  } catch (e) {
    error.value = e instanceof Error ? e.message : String(e)
  } finally {
    loading.value = false
  }
}
onMounted(load)
const scopes = computed(() => {
  const result: NonNullable<DesktopSessionRequest['accountScopes']> = {}
  for (const { scope } of rows.value) {
    if (
      scope.selection === 'none' ||
      (scope.selection === 'explicit' && scope.entries.every(entry => entry.selection === 'none'))
    )
      return null
    if (scope.selection === 'all') continue
    if (
      scope.entries.some(
        entry =>
          entry.selection !== 'none' &&
          (entry.missing ||
            (entry.selection === 'explicit' &&
              entry.selected.some(id => !entry.users.some(user => user.uid === id))))
      )
    )
      return null
    const entries = scopeRequest(scope).tasks['0'].children ?? {}
    result[scope.uid] = Object.fromEntries(
      Object.values(entries).map(entry => [
        entry.uid,
        Object.values(entry.children ?? {}).map(user => user.uid),
      ])
    )
  }
  return result
})
</script>
<template>
  <AppModal
    :open="true"
    :title="t('core.scheduler.control.runScopeTitle')"
    :ok-text="t('bootstrap.desktopSession.start')"
    :submitting="submitting"
    :ok-disabled="loading || !!error || !rows.length || !scopes"
    @cancel="emit('cancel')"
    @ok="scopes && emit('start', scopes)"
  >
    <a-spin v-if="loading" />
    <a-alert v-else-if="error" type="error" :message="error" show-icon>
      <template #action
        ><a-button @click="load">{{ t('core.apiErrors.retry') }}</a-button></template
      >
    </a-alert>
    <a-flex
      v-for="row in rows"
      v-else
      :key="row.scope.uid"
      justify="space-between"
      align="center"
      wrap
    >
      <span>{{ row.name }}</span
      ><SchedulerRunScope v-model="row.scope" has-target @refresh="load" />
    </a-flex>
  </AppModal>
</template>
