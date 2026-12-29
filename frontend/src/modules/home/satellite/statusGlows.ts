import type * as THREE from 'three'
import { SATELLITE_COLORS } from './config'
import type { StatusKind } from './motion'
import { createGlowSprite, RENDER_ORDER } from './sceneParts'

/** 两种场景共用的状态光晕。只为实际亮起的状态分配精灵，轮换时跨位置复用。 */
export class StatusGlows {
  private readonly sprites: THREE.Sprite[] = []
  private used = 0
  private errorSize = 0

  constructor(
    private readonly layer: THREE.Object3D,
    private readonly texture: THREE.Texture,
    private readonly size: number,
    private readonly offsets = { scheduled: 0, failed: 0 }
  ) {}

  begin(time: number): void {
    this.used = 0
    const pulse = 0.5 + 0.5 * Math.sin(time * 0.0016)
    this.errorSize = this.size * 1.08 * (1 + pulse * 0.04)
  }

  /** 状态相同时只画一次，状态不同时随两张图标交叉淡化。 */
  draw(
    position: THREE.Vector3,
    primary: StatusKind,
    secondary: StatusKind,
    weight: number,
    fade = 1
  ): void {
    if (primary === secondary) {
      this.show(position, primary, fade)
    } else {
      this.show(position, primary, fade * (1 - weight))
      this.show(position, secondary, fade * weight)
    }
  }

  private show(position: THREE.Vector3, kind: StatusKind, opacity: number): void {
    if (kind === 'idle' || opacity <= 0) return
    let sprite = this.sprites[this.used++]
    if (!sprite) {
      sprite = createGlowSprite(this.texture, RENDER_ORDER.satelliteGlow)
      this.layer.add(sprite)
      this.sprites.push(sprite)
    }
    const failed = kind === 'failed'
    const size = failed ? this.errorSize : this.size
    sprite.visible = true
    sprite.position.copy(position)
    sprite.position.z += this.offsets[kind]
    sprite.material.color.setHex(failed ? SATELLITE_COLORS.failed : SATELLITE_COLORS.active)
    sprite.material.opacity = (failed ? 0.42 : 0.62) * opacity
    sprite.scale.set(size, size, 1)
  }

  end(): void {
    for (let i = this.used; i < this.sprites.length; i++) this.sprites[i].visible = false
  }
}
