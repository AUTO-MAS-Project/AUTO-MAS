export const ORBIT_PERIOD_MS = 16000
const PER_RING = 6
const MAX_VISIBLE = PER_RING * 2
const TAU = Math.PI * 2

export interface OrbitSlot {
  ring: number
  baseAngle: number
}

/** 两轨共用角间距。奇数时第二轨留一个空位，避免两组图标在交叉处正好重叠。 */
export function getOrbitSlots(total: number, lagDegrees: readonly [number, number, number]) {
  const count = Math.min(total, MAX_VISIBLE)
  const ringCount = count > PER_RING ? 2 : 1
  const perRing = Math.ceil(count / ringCount)
  // 双轨分别有 4、5、6 个位置时，第二轨需要不同的起始角度。
  const lag = ringCount === 1 ? 0 : lagDegrees[perRing - 4]
  const slots = Array.from({ length: count }, (_, i): OrbitSlot => {
    const ring = i % ringCount
    const baseAngle = -(Math.floor(i / ringCount) * TAU) / perRing - (ring * lag * Math.PI) / 180
    return { ring, baseAngle }
  })
  return { ringCount, slots }
}

/** 星系两圆轨道同速，按透视投影后的卡边间距错开放置。 */
export function getGalaxyLayout(total: number) {
  return getOrbitSlots(total, [62, 44, 24])
}

export const ICON_FADE_MS = 600

/** 以经过远端为交接中点。主图始终是占比更高的一张，供点击和状态提示使用。 */
export function getOrbitIcon(
  index: number,
  baseAngle: number,
  total: number,
  elapsed: number,
  result = { primary: index, secondary: index, weight: 0 }
) {
  if (total <= MAX_VISIBLE) {
    result.primary = result.secondary = index
    result.weight = 0
    return result
  }
  const firstPass = ((Math.PI / 2 - baseAngle) / TAU) * ORBIT_PERIOD_MS
  const pass = Math.max(0, Math.round((elapsed - firstPass) / ORBIT_PERIOD_MS))
  const delta = elapsed - (firstPass + pass * ORBIT_PERIOD_MS)
  const from = (index + pass * MAX_VISIBLE) % total
  const to = (from + MAX_VISIBLE) % total
  // 平滑曲线的两端速度为零；按时间求值，丢帧或从后台恢复也不需要补播。
  const t = Math.max(0, 0.5 - Math.abs(delta) / ICON_FADE_MS)
  result.primary = delta < 0 ? from : to
  result.secondary = delta < 0 ? to : from
  result.weight = t * t * (3 - 2 * t)
  return result
}
