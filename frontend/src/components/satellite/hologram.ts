import * as THREE from 'three'
import { SATELLITE_CONFIG as C } from './config'
import { createCanvasTexture, RENDER_ORDER } from './sceneParts'
import { measureBadgeOffsets } from './statusDecor'

// 周围留出 16% 的透明区域，容纳色散和微光。点击范围仍按图标本身算。
const PADDING = 1.32
const FIELD_SIZE = 160
const RANGE = 0.15

/** 由透明通道生成单通道有符号距离图。图标加载时只做一次，动画期间直接采样。 */
function createContour(source: HTMLCanvasElement, ratio: THREE.Vector2) {
  const n = FIELD_SIZE
  const canvas = document.createElement('canvas')
  canvas.width = canvas.height = n
  const ctx = canvas.getContext('2d')!
  const w = n / ratio.x
  const h = n / ratio.y
  ctx.drawImage(source, (n - w) / 2, (n - h) / 2, w, h)
  const rgba = ctx.getImageData(0, 0, n, n).data
  const inside = new Uint8Array(n * n)
  const distances = new Float32Array(n * n)
  for (let i = 0; i < inside.length; i++) inside[i] = rgba[i * 4 + 3] > 100 ? 1 : 0

  // 从轮廓向内外各传播距离，斜向相邻像素相距 √2。最外圈留白，不参与传播。
  distances.fill(n)
  for (let i = n + 1; i < n * n - n - 1; i++) {
    if (
      inside[i] !== inside[i - 1] ||
      inside[i] !== inside[i + 1] ||
      inside[i] !== inside[i - n] ||
      inside[i] !== inside[i + n]
    )
      distances[i] = 0.5
  }
  for (const direction of [1, -1]) {
    const end = direction === 1 ? n * n - n - 1 : n
    for (let i = direction === 1 ? n + 1 : n * n - n - 2; i !== end; i += direction) {
      const row = i - direction * n
      distances[i] = Math.min(
        distances[i],
        distances[i - direction] + 1,
        distances[row] + 1,
        Math.min(distances[row - 1], distances[row + 1]) + Math.SQRT2
      )
    }
  }
  const data = new Uint8ClampedArray(n * n)
  const scale = ((PADDING / n) * 255) / (2 * RANGE)
  for (let i = 0; i < data.length; i++)
    data[i] = 127.5 + (inside[i] ? -1 : 1) * distances[i] * scale
  const field = new THREE.DataTexture(new Uint8Array(data.buffer), n, n, THREE.RedFormat)
  field.flipY = true
  field.minFilter = field.magFilter = THREE.LinearFilter
  field.needsUpdate = true
  return { contour: field, badgeOffsets: measureBadgeOffsets(rgba, n, PADDING) }
}

export function createHologramIcon(canvas: HTMLCanvasElement) {
  const longSide = Math.max(canvas.width, canvas.height)
  const ratio = new THREE.Vector2(longSide / canvas.width, longSide / canvas.height).multiplyScalar(
    PADDING
  )
  return { textureMap: createCanvasTexture(canvas), ...createContour(canvas, ratio), ratio }
}

type HologramIcon = ReturnType<typeof createHologramIcon>

/** 两个混合通道可能同时引用此对象，原位替换也能更新不参与轮换的卫星。 */
export function replaceHologramIcon(image: HologramIcon, canvas: HTMLCanvasElement) {
  const { textureMap, contour } = image
  Object.assign(image, createHologramIcon(canvas))
  textureMap.dispose()
  contour.dispose()
}

export function createHologramGeometry() {
  const size = C.satelliteSize * PADDING
  return new THREE.PlaneGeometry(size, size)
}

/** 同场景所有图标共享一个平面，材质独立控制透明度和轮换。 */
export function createHologram(icon: HologramIcon, geometry: THREE.PlaneGeometry) {
  const uniforms = {
    primary: { value: icon },
    secondary: { value: icon },
    weight: { value: 0 },
    dark: { value: 0 },
    clock: { value: 0 },
    opacity: { value: 0 },
    pulse: { value: 0 },
  }
  const material = new THREE.ShaderMaterial({
    uniforms,
    transparent: true,
    depthWrite: false,
    side: THREE.DoubleSide,
    forceSinglePass: true,
    vertexShader: /* glsl */ `
      varying vec2 vUv;
      void main() {
        vUv = uv;
        gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.);
      }
    `,
    fragmentShader: HOLOGRAM_FRAGMENT,
  })
  const root = new THREE.Mesh(geometry, material)
  root.renderOrder = RENDER_ORDER.satelliteIcon
  root.scale.setScalar(0.001)
  return { root, uniforms }
}

const HOLOGRAM_FRAGMENT = /* glsl */ `
  struct Icon {
    sampler2D textureMap;
    sampler2D contour;
    vec2 ratio;
  };
  uniform Icon primary;
  uniform Icon secondary;
  uniform float weight;
  uniform float opacity;
  uniform float pulse;
  uniform float dark;
  uniform float clock;
  varying vec2 vUv;

  float distanceAt(Icon icon, vec2 uv) {
    return (texture2D(icon.contour, uv).r - 0.5) * ${2 * RANGE};
  }

  float glow(float distance, float width) {
    float r = distance / width;
    return exp(-r * r);
  }

  // 颜色在显示空间调制，返回预乘透明度，用于混合两张不规则轮廓。
  vec4 projectIcon(Icon icon, vec2 uv, vec2 scan) {
    vec2 p = (uv - 0.5) * icon.ratio + 0.5;
    vec4 src = sRGBTransferOETF(texture2D(icon.textureMap, p));
    if (any(greaterThan(abs(p - 0.5), vec2(0.5)))) src = vec4(0.0);
    vec3 cyan = mix(vec3(0.16, 0.64, 0.94), vec3(0.18, 0.93, 1.0), dark);
    vec3 violet = mix(vec3(0.46, 0.35, 0.96), vec3(0.82, 0.53, 1.0), dark);
    float light = dot(src.rgb, vec3(0.25, 0.61, 0.14));
    vec3 shadow = mix(vec3(0.18, 0.23, 0.59), vec3(0.13, 0.29, 0.54), dark);
    vec3 tint = mix(shadow, mix(cyan, vec3(1.0), 0.34), light);
    vec3 color = mix(src.rgb, tint, 0.36);
    color += cyan * (0.055 + 0.11 * scan.x);
    color *= 1.0 - 0.12 * scan.y;
    color += cyan * 0.34 * glow(uv.y - 0.08 - mod(clock * 0.00014, 0.86), 0.011);

    float d = distanceAt(icon, uv);
    vec2 shift = vec2(0.015, 0.006);
    float left = distanceAt(icon, uv + shift);
    float right = distanceAt(icon, uv - shift);
    float edge = glow(min(abs(left), abs(right)), 0.013);
    vec3 outline = mix(cyan, violet, smoothstep(-0.012, 0.012, left - right));
    color = mix(outline, color, src.a) + 0.30 * cyan * glow(d, 0.008);
    float alpha = max(src.a * 0.94, max(0.89 * edge, 0.42 * glow(d, 0.061)));
    return vec4(color * alpha, alpha);
  }

  void main() {
    vec2 uv = vec2(gl_FrontFacing ? vUv.x : 1.0 - vUv.x, vUv.y);
    // 远处缩小时淡出扫描纹，避免亚像素线条闪烁。
    float line = 0.5 + 0.5 * cos(6.283 * uv.y * 62.0);
    vec2 scan = vec2(line, 1.0 - line) * (1.0 - smoothstep(0.004, 0.014, fwidth(uv.y)));
    vec4 c = projectIcon(primary, uv, scan);
    if (weight > 0.0) c = mix(c, projectIcon(secondary, uv, scan), weight);
    if (c.a < 0.002) discard;
    gl_FragColor = vec4(c.rgb / c.a + pulse * mix(vec3(-0.09, 0.10, 0.22), vec3(0.14, 0.26, 0.32), dark), c.a * opacity);
  }
`
