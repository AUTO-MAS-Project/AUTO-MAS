import { computed, ref, watch } from 'vue'
import type { BlockView } from './blockModel'

/** 停在一块上多久才出提示，路过不出 */
const TIP_DELAY = 260

/** 鼠标停在哪一块上，提示摆在哪。 */
export function useBlockTip(blocks: () => readonly BlockView[]) {
  const spot = ref<{ id: string; x: number; y: number } | null>(null)
  let timer: ReturnType<typeof setTimeout> | undefined

  function hover(event: Pick<PointerEvent, 'clientX' | 'clientY'>, { id }: BlockView) {
    const next = { id, x: event.clientX, y: event.clientY }
    clearTimeout(timer)
    if (spot.value) spot.value = next
    else timer = setTimeout(() => (spot.value = next), TIP_DELAY)
  }

  function leave() {
    clearTimeout(timer)
    spot.value = null
  }

  /** 那一块现在的样子；撤销、改安排以后可能已经没了。 */
  const block = computed(() => {
    const id = spot.value?.id
    return id === undefined ? undefined : blocks().find(one => one.id === id)
  })
  // 没了，或者跑完缩成一条细线：原来的元素已经不在，等不到「鼠标离开」
  watch(block, (now, old) => {
    if (!now || (now.id === old?.id && now.bare !== old.bare)) leave()
  })

  const tip = computed(() => {
    if (!spot.value || !block.value) return null
    const { x, y } = spot.value
    return { block: block.value, x, y }
  })
  return { tip, hover, leave }
}
