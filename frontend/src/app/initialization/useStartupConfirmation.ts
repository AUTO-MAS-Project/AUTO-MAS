import { computed, ref, watch, type Ref } from 'vue'
import type { StartupPlan } from '../../../electron/services/runtime/pluginConflictReport'

/** 只在启动确认页挂载期间计时。临时移出插件必须由用户核对后决定。 */
export function useStartupConfirmation(
  plan: Readonly<Ref<StartupPlan>>,
  respond: (accepted: boolean) => Promise<void>
) {
  const failed = ref(false)
  const remaining = ref(10)
  const paused = ref(false)
  const pending = ref(false)
  const automatic = computed(
    () => !plan.value.changes.uninstalls.length && !plan.value.changes.explicitUninstalls?.length
  )
  let deadline = 0
  function reset() {
    if (!automatic.value || pending.value || paused.value) return
    deadline = Date.now() + 10000
    remaining.value = 10
  }

  async function answer(accepted: boolean) {
    if (pending.value) return
    const current = plan.value
    pending.value = true
    failed.value = false
    try {
      await respond(accepted)
    } catch {
      if (current === plan.value) {
        failed.value = true
        paused.value = true
        pending.value = false
      }
    }
  }
  watch(
    plan,
    () => {
      failed.value = false
      pending.value = false
      paused.value = false
      reset()
    },
    { immediate: true, flush: 'sync' }
  )
  watch(
    [plan, paused, pending],
    ([current, stopped, busy], _, cleanup) => {
      if (stopped || busy || !automatic.value) return
      reset()
      const timer = setInterval(() => {
        if (current !== plan.value || paused.value || pending.value) return
        remaining.value = Math.max(0, Math.ceil((deadline - Date.now()) / 1000))
        if (remaining.value === 0) void answer(true)
      }, 200)
      cleanup(() => clearInterval(timer))
    },
    { immediate: true }
  )
  return { failed, remaining, paused, pending, automatic, reset, answer }
}
