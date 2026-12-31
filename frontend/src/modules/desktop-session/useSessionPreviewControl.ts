import { onScopeDispose, ref, watch } from 'vue'

type Mode = 'mas' | 'manual'

export function useSessionPreviewControl(
  current: () => Mode | null | undefined,
  request: (mode: Mode) => Promise<Mode | 'cancelled' | null | undefined>,
  session?: () => unknown
) {
  const changingControl = ref(false)
  const controlNotice = ref<'mas' | 'failed'>()
  let timer: ReturnType<typeof setTimeout> | undefined
  let generation = 0

  function clearControlNotice() {
    clearTimeout(timer)
    controlNotice.value = undefined
  }

  function reset() {
    generation++
    changingControl.value = false
    clearControlNotice()
  }

  if (session) watch(session, reset, { flush: 'sync' })
  watch(
    current,
    mode => {
      if (!mode) reset()
      else if (mode !== controlNotice.value) clearControlNotice()
    },
    { flush: 'sync' }
  )
  onScopeDispose(reset)

  async function changeControlMode(mode: Mode) {
    if (changingControl.value || !current() || current() === mode) return
    clearControlNotice()
    changingControl.value = true
    const token = generation
    try {
      const confirmed = await request(mode)
      if (token !== generation || confirmed === 'cancelled') return
      if (confirmed !== mode) controlNotice.value = 'failed'
      else if (mode === 'mas') {
        controlNotice.value = 'mas'
        timer = setTimeout(clearControlNotice, 6000)
      }
    } catch {
      if (token === generation) controlNotice.value = 'failed'
    } finally {
      if (token === generation) changingControl.value = false
    }
  }

  return { changingControl, controlNotice, changeControlMode, clearControlNotice }
}
