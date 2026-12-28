import {
  computed,
  onActivated,
  onBeforeUnmount,
  onDeactivated,
  onMounted,
  ref,
  shallowRef,
  watch,
} from 'vue'
import { useDocumentVisibility } from '@vueuse/core'
import { createClock, dayOf } from './model/clock'
import { hostWall } from './model/configTime'

/**
 * 时间轴的「现在」，每秒走一次；切到别的页面、窗口最小化时停。
 *
 * 一直按主机的墙钟走：远程网页可能开在另一个时区。过了零点换基准日，「今天」才还是今天。
 */
export function useTimelineClock() {
  const clock = shallowRef(createClock(hostWall(new Date())))
  const now = ref(clock.value.toMinute(hostWall(new Date())))
  let timer: number | undefined

  function tick() {
    const wall = hostWall(new Date())
    const minute = clock.value.toMinute(wall)
    if (dayOf(minute) !== 0) clock.value = createClock(wall)
    now.value = clock.value.toMinute(wall)
  }
  function stop() {
    window.clearInterval(timer)
    timer = undefined
  }
  function start() {
    if (timer !== undefined) return
    tick()
    timer = window.setInterval(tick, 1000)
  }
  let active = false
  const visibility = useDocumentVisibility()
  const follow = () => (active && visibility.value === 'visible' ? start() : stop())
  const activate = (on: boolean) => {
    active = on
    follow()
  }
  watch(visibility, follow)
  onMounted(() => activate(true))
  onActivated(() => activate(true))
  onDeactivated(() => activate(false))
  onBeforeUnmount(() => activate(false))
  return {
    clock: computed(() => clock.value),
    now,
    toMinute: (instant: string) => clock.value.toMinute(hostWall(new Date(instant))),
  }
}
