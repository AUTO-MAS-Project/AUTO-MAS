import { getOrbitSlots } from '../satellite/orbitLayout'
import type { GlowAppearance } from '../satellite/motion'
import { SATELLITE_COLORS, SATELLITE_CONFIG as C } from './config'

// ==================== 轨道与投影 ====================

export function easeOutCubic(t: number): number {
  return 1 - Math.pow(1 - t, 3)
}

/** 透视强度是轨道半径与相机距离的比值。相机只沿 Z 轴观察，图标始终与屏幕平行。 */
export const CAMERA_DISTANCE = C.orbitRadius / C.perspective

export function getOrbitLayout(total: number) {
  const { ringCount, slots } = getOrbitSlots(total, [75, 17, 33])
  const rolls = ringCount === 2 ? [-C.doubleRoll, C.doubleRoll] : [C.singleRoll]
  return { rolls, slots }
}

export function getCameraFov(aspect: number): number {
  const halfWidth = C.orbitRadius / Math.sqrt(1 - C.perspective ** 2) + C.satelliteCardSize
  const halfHeight = Math.max(C.containerHeight / 2, halfWidth / aspect)
  return (2 * Math.atan(halfHeight / CAMERA_DISTANCE) * 180) / Math.PI
}

// ==================== 入场 ====================

/** 入场总时长：中心先出，卫星依次隔 cardAppearDelay 跟上 */
export function getAppearDuration(satelliteCount: number): number {
  return C.cardAppearDelay * (satelliteCount + 1) + C.cardAppearDuration
}

/**
 * 入场进度（已缓动），同时用作卡片的透明度和缩放。
 * order 为 0 是中心图标，第 i 颗卫星是 i + 1。
 */
export function getAppearProgress(elapsed: number, order: number): number {
  const progress = Math.min(1, (elapsed - C.cardAppearDelay * order) / C.cardAppearDuration)
  return easeOutCubic(Math.max(0, progress))
}

// ==================== 状态光晕 ====================

/** 中心光晕：有新版本时彩虹闪烁，平时绿色常亮 */
export type CenterGlowMode = 'rainbow' | 'green'

export function getCenterGlow(mode: CenterGlowMode, time: number): GlowAppearance {
  if (mode === 'rainbow') {
    const flash = 0.5 + 0.5 * Math.sin(time * 0.006)
    return {
      color: [(time * 0.0008) % 1, 0.75, 0.6],
      opacity: 0.58 + flash * 0.34,
      size: C.centerCardSize * (C.glowSizeMultiplier * 0.82 + flash * 0.1),
    }
  }

  return {
    color: SATELLITE_COLORS.active,
    opacity: 0.85,
    size: C.centerCardSize * C.glowSizeMultiplier * 0.85,
  }
}
