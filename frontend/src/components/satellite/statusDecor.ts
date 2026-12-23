import * as THREE from 'three'
import { SATELLITE_CONFIG as C } from './config'
import type { StatusKind } from './motion'
import { createCanvasTexture, RENDER_ORDER } from './sceneParts'

type BadgeKind = Exclude<StatusKind, 'idle'>
type BadgeOffsets = Record<BadgeKind, number>

const COLORS = {
  light: {
    scheduled: ['#009e85', '#007b80', '#0299ac'],
    failed: ['#f34267', '#ce2349', '#ed5d36'],
  },
  dark: { scheduled: ['#0ddbce', '#2ff4d3', '#9fffee'], failed: ['#ff5973', '#ff788b', '#ffb69c'] },
}

// 徽标沿右上方移动，距离以图标长边为单位。三角形的底角需要更多留白。
const RIGHT = 0.733
const UP = 0.68
const BADGE_SIZE = 0.371

/** 复用全息轮廓的采样结果。沿右上方向找到能避开所有可见像素的最近位置。 */
export function measureBadgeOffsets(
  rgba: Uint8ClampedArray,
  size: number,
  padding: number
): BadgeOffsets {
  function measure(clearance: number) {
    let offset = 0.465
    for (let y = 0; y < size / 2; y++) {
      for (let x = size / 2; x < size; x++) {
        if (rgba[(y * size + x) * 4 + 3] < 86) continue
        const dx = ((x + 0.5) / size - 0.5) * padding
        const dy = (0.5 - (y + 0.5) / size) * padding
        // 像素到移动轴的垂距小于留白半径时，解出沿轴的安全距离。
        const perpendicular = dx * UP - dy * RIGHT
        if (Math.abs(perpendicular) >= clearance) continue
        const along = dx * RIGHT + dy * UP
        offset = Math.max(offset, along + Math.sqrt(clearance ** 2 - perpendicular ** 2))
      }
    }
    return offset
  }
  return { scheduled: measure(0.185), failed: measure(0.225) }
}

/** 透明底线性时钟和警告三角，渐变与微光只沿笔画绘制。 */
function drawBadge(kind: BadgeKind, dark: boolean): THREE.CanvasTexture {
  const canvas = document.createElement('canvas')
  canvas.width = canvas.height = 256
  const ctx = canvas.getContext('2d')!
  ctx.scale(8, 8)
  const [glow, middle, highlight] = COLORS[dark ? 'dark' : 'light'][kind]
  const edge = new Path2D()
  const details = new Path2D()
  if (kind === 'failed') {
    edge.moveTo(14.22, 6.65)
    edge.quadraticCurveTo(16, 3.58, 17.78, 6.65)
    edge.lineTo(27.54, 23.43)
    edge.quadraticCurveTo(29.3, 26.54, 25.56, 26.54)
    edge.lineTo(6.44, 26.54)
    edge.quadraticCurveTo(2.7, 26.54, 4.46, 23.43)
    edge.closePath()
    details.moveTo(16, 12.2)
    details.lineTo(16, 18.4)
    details.moveTo(16, 22.02)
    details.lineTo(16, 22.14)
  } else {
    edge.arc(16, 16, 10.95, 0, Math.PI * 2)
    details.moveTo(16, 9.9)
    details.lineTo(16, 16.1)
    details.lineTo(20.5, 18.8)
  }
  ctx.lineJoin = ctx.lineCap = 'round'
  const gradient = ctx.createLinearGradient(5, 3, 25, 30)
  gradient.addColorStop(0, highlight)
  gradient.addColorStop(0.53, middle)
  gradient.addColorStop(1, glow)
  ctx.strokeStyle = gradient
  ctx.shadowColor = glow
  for (const path of [edge, details]) {
    ctx.lineWidth = path === edge ? 2.18 : 2.45
    ctx.shadowBlur = dark ? 28 : 19
    ctx.globalAlpha = dark ? 0.75 : 0.32
    ctx.stroke(path)
    ctx.shadowBlur = 0
    ctx.globalAlpha = 1
    ctx.stroke(path)
  }
  return createCanvasTexture(canvas)
}

export function createStatusBadge(): THREE.Sprite {
  const badge = new THREE.Sprite(new THREE.SpriteMaterial({ transparent: true, depthWrite: false }))
  badge.renderOrder = RENDER_ORDER.effect
  badge.visible = false
  return badge
}

/** 同场景按需共享四种明暗贴图，空闲时不绘制徽标。 */
export class SatelliteBadges {
  readonly textures = new Map<string, THREE.CanvasTexture>()

  update(
    badge: THREE.Sprite,
    kind: BadgeKind,
    options: {
      root: THREE.Mesh
      camera: THREE.Camera
      dark: boolean
      fade: number
      primary: BadgeOffsets
      secondary: BadgeOffsets
      weight: number
    }
  ): void {
    const { root, camera, dark, fade, primary, secondary, weight } = options
    if (!root.visible || root.scale.x <= 0.05 || fade <= 0.01) {
      badge.visible = false
      return
    }

    const key = dark ? 'dark-' + kind : 'light-' + kind
    let texture = this.textures.get(key)
    if (!texture) {
      texture = drawBadge(kind, dark)
      this.textures.set(key, texture)
    }
    badge.visible = true
    badge.material.map = texture
    badge.material.opacity = Math.min(1, fade * 1.24)
    const size = C.satelliteSize * root.scale.x
    // 相同状态轮换时，锚点跟随两枚图标的轮廓平滑移动。
    const offset = THREE.MathUtils.lerp(primary[kind], secondary[kind], weight)
    badge.position
      .set(RIGHT * offset, UP * offset, 0.036)
      .multiplyScalar(size)
      .applyQuaternion(camera.quaternion)
      .add(root.position)
    badge.scale.setScalar(size * BADGE_SIZE)
  }
}
