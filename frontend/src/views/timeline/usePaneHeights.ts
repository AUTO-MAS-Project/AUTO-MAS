import { computed, onScopeDispose, ref, watch, type Ref } from 'vue'
import { useElementSize } from '@vueuse/core'
import { clampTop, FOLDED_HEIGHT, topHeight, topMax, TOP_MIN } from './paneHeights'

/** 收起、展开动多久，和 timelinePage.css 里的过渡一致 */
const FOLD_MS = 240

/** 上半和时间轴各多高，中间那条能拖。 */
export function usePaneHeights(
  body: Ref<HTMLElement | null>,
  gap: number,
  rows: () => number,
  collapsed: Ref<boolean>
) {
  const { height } = useElementSize(body)
  const room = ref(0)
  // 切去别的页面时量到的是 0，留着原来的，回来不用重新排
  watch(height, value => {
    if (value) room.value = value - gap
  })
  const wanted = ref<number | null>(null)

  const openTop = computed(() => topHeight(room.value, rows(), wanted.value))
  const foldedTop = computed(() => Math.max(TOP_MIN, room.value - FOLDED_HEIGHT))
  const top = computed(() => (collapsed.value ? foldedTop.value : openTop.value))
  /** 时间轴本体一直按展开时的高度排，收起、展开的过程中行高才不会跟着变 */
  const boardHeight = computed(() => room.value - openTop.value)

  // 只有收起、展开才滑，拖分隔线和拉窗口不滑
  const folding = ref(false)
  let timer: ReturnType<typeof setTimeout> | undefined
  watch(collapsed, () => {
    folding.value = true
    clearTimeout(timer)
    timer = setTimeout(() => (folding.value = false), FOLD_MS + 20)
  })
  onScopeDispose(() => clearTimeout(timer))

  /** 拖分隔线：拖到底就收起来，往上拖又展开。 */
  const onSplitDown = (event: PointerEvent) => {
    if (event.button !== 0) return
    event.preventDefault()
    const handle = event.currentTarget as HTMLElement
    handle.setPointerCapture(event.pointerId)
    const startY = event.clientY
    const startTop = top.value
    const startWanted = wanted.value
    // 从收着开始往上拉的，动一点就展开；拉回过正常高度，再往下才又收
    let opening = collapsed.value
    let armed = !opening
    const onMove = (move: PointerEvent) => {
      const next = startTop + move.clientY - startY
      const max = topMax(room.value)
      if (next < max + 60) armed = true
      if (!collapsed.value && armed && next > max + 110) {
        armed = false
        collapsed.value = true
        // 再展开时回到拖之前的高度
        wanted.value = startWanted
        return
      }
      if (collapsed.value && next > (opening ? foldedTop.value - 24 : max + 60)) return
      opening = false
      collapsed.value = false
      wanted.value = clampTop(room.value, next)
    }
    handle.addEventListener('pointermove', onMove)
    // 松手和被打断都会走到这里
    handle.addEventListener(
      'lostpointercapture',
      () => handle.removeEventListener('pointermove', onMove),
      { once: true }
    )
  }

  return { top, boardHeight, folding, onSplitDown }
}
