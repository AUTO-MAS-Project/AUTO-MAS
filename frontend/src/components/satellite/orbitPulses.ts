import * as THREE from 'three'
import { RENDER_ORDER } from './sceneParts'

const PULSE_MS = 820
const MAX_PULSES = 12
const SEGMENTS = 36
const STRIDE = 6
const VERTICES = 2 * (SEGMENTS + 1) + 4
const { smoothstep } = THREE.MathUtils
type OrbitSampler = (point: THREE.Vector3, offset: number) => void

/** 先点亮，随后逐渐减弱。星系的余光转交给星核，经典则在轨道上耗尽。 */
function energyAt(progress: number, toCore: boolean): number {
  const ignite = smoothstep(progress, 0, 0.12)
  return ignite * (1 - smoothstep(progress, toCore ? 0.48 : 0.12, toCore ? 0.84 : 1))
}

/** 光芯和外晕分别调色。透明度只描述横截面的形状，时间曲线控制发光强度和宽度。 */
function pulseMaterial() {
  return new THREE.ShaderMaterial({
    transparent: true,
    depthWrite: false,
    depthTest: false,
    side: THREE.DoubleSide,
    forceSinglePass: true,
    uniforms: { dark: { value: 0 } },
    vertexShader: /* glsl */ `
      attribute vec4 profile;
      varying vec4 vProfile;
      void main() {
        gl_Position = vec4(position.xy, 0.0, 1.0);
        vProfile = profile;
      }
    `,
    fragmentShader: /* glsl */ `
      uniform float dark;
      varying vec4 vProfile;
      void main() {
        // 光头采用径向分布，尾迹采用沿线渐细的横截面。
        bool head = vProfile.w > 0.5;
        float r = head ? length(vProfile.xy) : abs(vProfile.x);
        float energy = vProfile.z * (head ? 1.0 : vProfile.y * vProfile.y);
        float core = exp(-(head ? 66.0 : 36.0) * r * r);
        float bloom = exp(-5.4 * r * r);
        float coverage = min(1.0, core + bloom * (head ? 0.54 : 0.32));
        // 浅色用靛蓝衬出青蓝光芯；深色压低外晕亮度，中心接近冷白。
        vec3 day = mix(vec3(0.76,0.81,0.93), vec3(0.16,0.32,0.73), sqrt(energy));
        day += vec3(0.00,0.40,0.27) * energy;
        if (head) day += vec3(0.84,0.26,0.06) * core * energy * energy;
        vec3 night = vec3(0.10,0.14,0.23) + vec3(0.12,0.58,0.83) * energy;
        night += vec3(0.67,0.32,0.13) * core * energy * (head ? 1.0 : 0.46);
        gl_FragColor = vec4(mix(day, night, dark), coverage);
      }
    `,
  })
}

/** 把所有点击光流合在一次绘制里。按屏幕法线铺开连续光带，轨道转弯时不会叠出亮斑。 */
export class OrbitPulses {
  private readonly samples = Array.from({ length: SEGMENTS + 1 }, () => new THREE.Vector3())
  private readonly normal = new THREE.Vector2()
  private readonly buffer: THREE.InterleavedBuffer
  private readonly mesh: THREE.Mesh<THREE.BufferGeometry, THREE.ShaderMaterial>
  private count = 0
  private cursor = 0
  private readonly viewport = new THREE.Vector2()
  private readonly active: {
    slot: number
    icon: number
    start: number
    sample: OrbitSampler
    light: number
  }[] = []
  impact = 0

  constructor(
    scene: THREE.Scene,
    private readonly camera: THREE.Camera,
    private readonly renderer: THREE.WebGLRenderer
  ) {
    const geometry = new THREE.BufferGeometry()
    this.buffer = new THREE.InterleavedBuffer(
      new Float32Array(MAX_PULSES * 2 * VERTICES * STRIDE),
      STRIDE
    )
    this.buffer.setUsage(THREE.DynamicDrawUsage)
    geometry.setAttribute('position', new THREE.InterleavedBufferAttribute(this.buffer, 2, 0))
    geometry.setAttribute('profile', new THREE.InterleavedBufferAttribute(this.buffer, 4, 2))
    const indices: number[] = []
    for (let i = 0; i < MAX_PULSES * 2; i++) {
      const first = i * VERTICES
      for (let j = 0; j <= SEGMENTS; j++) {
        const k = first + 2 * j + (j === SEGMENTS ? 2 : 0)
        indices.push(k, k + 1, k + 2, k + 1, k + 3, k + 2)
      }
    }
    geometry.setIndex(indices)
    this.mesh = new THREE.Mesh(geometry, pulseMaterial())
    this.mesh.frustumCulled = false
    this.mesh.visible = false
    this.mesh.renderOrder = RENDER_ORDER.effect
    scene.add(this.mesh)
  }

  get busy(): boolean {
    return this.active.length > 0
  }

  /** 同一图标连点时让前一道光走完，限制极端连点的几何开销。 */
  trigger(slot: number, icon: number, start: number, sample: OrbitSampler): void {
    if (this.active.length === MAX_PULSES) this.active.shift()
    this.active.push({ slot, icon, start, sample, light: 0 })
  }

  clear(): void {
    this.active.length = 0
    this.mesh.visible = false
    this.impact = 0
  }

  light(slot: number, icon: number, weight: number): number {
    let strength = 0
    for (const pulse of this.active) {
      if (slot !== pulse.slot) continue
      const share = icon === pulse.icon ? 1 - weight : weight
      strength = Math.max(strength, pulse.light * share)
    }
    return strength
  }

  update(time: number, dark: boolean, center?: THREE.Vector3): void {
    if (!this.busy) return
    this.count = 0
    this.cursor = 0
    this.impact = 0
    this.renderer.getSize(this.viewport)
    for (let i = this.active.length - 1; i >= 0; i--) {
      const pulse = this.active[i]
      const progress = (time - pulse.start) / PULSE_MS
      if (progress >= 1) this.active.splice(i, 1)
      else pulse.light = this.emit(Math.max(0, progress), pulse.sample, center)
    }
    this.commit(dark)
  }

  private emit(progress: number, sample: OrbitSampler, center?: THREE.Vector3): number {
    const energy = energyAt(progress, !!center)
    if (center) {
      const response = smoothstep(progress, 0.57, 0.78) * (1 - smoothstep(progress, 0.78, 1))
      this.impact = Math.max(this.impact, response)
    }
    if (energy > 0.001) {
      this.trail(progress, energy, sample, 1, center)
      if (!center) this.trail(progress, energy, sample, -1)
    }
    return smoothstep(progress, 0, 0.09) * (1 - smoothstep(progress, 0.09, 0.42))
  }

  private trail(
    progress: number,
    energy: number,
    sample: OrbitSampler,
    direction: number,
    center?: THREE.Vector3
  ): void {
    const { x: width, y: height } = this.viewport
    const head = center ? progress / 0.84 : progress
    // 采样过去一段时间的轨迹，接近终点时减速，尾迹也随之缩短。
    for (let i = 0; i <= SEGMENTS; i++) {
      const t = head - Math.min(head, 0.27) * (1 - i / SEGMENTS)
      const distance = t * (1.12 + t * (0.76 - 0.88 * t))
      const p = this.samples[i]
      sample(p, center ? distance * 0.94 : direction * distance * 1.48)
      if (center) p.lerp(center, smoothstep(distance, 0.4, 1))
      p.project(this.camera)
    }
    const radius = Math.sqrt(energy)
    for (let i = 0; i <= SEGMENTS; i++) {
      const prev = this.samples[Math.max(0, i - 1)]
      const next = this.samples[Math.min(SEGMENTS, i + 1)]
      const f = i / SEGMENTS
      const n = this.normal
        .set((prev.y - next.y) * height, (next.x - prev.x) * width)
        .setLength(12 * radius * f)
      this.vertex(this.samples[i], -n.x, -n.y, -1, f, energy, 0)
      this.vertex(this.samples[i], n.x, n.y, 1, f, energy, 0)
    }
    const p = this.samples[SEGMENTS]
    const r = 30 * radius
    this.vertex(p, -r, -r, -1, -1, energy, 1)
    this.vertex(p, r, -r, 1, -1, energy, 1)
    this.vertex(p, -r, r, -1, 1, energy, 1)
    this.vertex(p, r, r, 1, 1, energy, 1)
    this.count++
  }

  private vertex(
    p: THREE.Vector3,
    dx: number,
    dy: number,
    x: number,
    y: number,
    energy: number,
    head: number
  ): void {
    const data = this.buffer.array
    const i = this.cursor
    data[i] = p.x + dx / this.viewport.x
    data[i + 1] = p.y + dy / this.viewport.y
    data[i + 2] = x
    data[i + 3] = y
    data[i + 4] = energy
    data[i + 5] = head
    this.cursor += STRIDE
  }

  private commit(dark: boolean): void {
    this.mesh.visible = this.count > 0
    if (!this.count) return
    this.mesh.geometry.setDrawRange(0, this.count * (SEGMENTS + 1) * 6)
    this.buffer.clearUpdateRanges()
    this.buffer.addUpdateRange(0, this.cursor)
    this.buffer.needsUpdate = true
    this.mesh.material.uniforms.dark.value = dark ? 1 : 0
  }
}
