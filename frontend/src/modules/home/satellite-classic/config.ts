import { ORBIT_PERIOD_MS } from '../satellite/orbitLayout'

/** 轨道半径与卡片尺寸按中心平面的 CSS 像素定义，窄窗口等比例适配。 */
export const SATELLITE_CONFIG = {
  containerHeight: 400,
  orbitRadius: 314,
  perspective: 0.25,
  orbitElevation: Math.PI / 20, // 9°
  singleRoll: -5,
  doubleRoll: 17,
  orbitPeriodMs: ORBIT_PERIOD_MS,
  centerCardSize: 84,
  satelliteCardSize: 56,
  cardAppearDelay: 150,
  cardAppearDuration: 400,
  glowSizeMultiplier: 3.5,
  activityGlowZOffset: -5,
  errorGlowZOffset: -3,
} as const

export const SATELLITE_COLORS = {
  /** 排队、运行中的光晕，也是中心图标平时的光晕 */
  active: 0x6ce08a,
  orbitDark: 0xbac4ef,
  orbitLight: 0x66719d,
} as const

/** 中心图标按下去时的形变，照 dsh-whale-widget 的 SQUISH 加大幅度：压扁、横向撑开 */
export const CENTER_PRESS_SCALE_X = 1.15
export const CENTER_PRESS_SCALE_Y = 0.75
