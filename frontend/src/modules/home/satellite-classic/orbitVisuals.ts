import * as THREE from 'three'
import { SATELLITE_CONFIG as C } from './config'
import { CAMERA_DISTANCE } from './motion'

/** 留出左右两端的状态光晕和点击光流范围，不为整行空白创建绘制缓冲。 */
export function getDrawWidth(hostWidth: number): number {
  return Math.max(1, Math.min(912, hostWidth))
}

/** 轨道线和图标共用同一圆轨道。返回 0（最近）到 1（最远），供远端淡化。 */
export function setOrbitPosition(
  target: THREE.Vector3,
  angle: number,
  plane: THREE.Quaternion
): number {
  const sin = Math.sin(angle)
  target.set(C.orbitRadius * Math.cos(angle), 0, -C.orbitRadius * sin).applyQuaternion(plane)
  return (sin + 1) / 2
}

/** 用静态渐隐边缘绘制细轨道，无须对整张透明画布开启多重采样。 */
export function createOrbitLine(plane: THREE.Quaternion, material: THREE.MeshBasicMaterial) {
  const segments = 192
  const points: THREE.Vector3[] = []
  const opacity: number[] = []
  for (let i = 0; i < segments; i++) {
    const point = new THREE.Vector3()
    const far = setOrbitPosition(point, (i / segments) * 2 * Math.PI, plane)
    // 投影到中心平面后沿法线扩边，避免椭圆上、下两边变细。
    points.push(point.multiplyScalar(CAMERA_DISTANCE / (CAMERA_DISTANCE - point.z)))
    opacity.push(0.55 - 0.34 * far)
  }
  const vertices: number[] = []
  const colors: number[] = []
  const indices: number[] = []
  const normal = new THREE.Vector2()
  points.forEach(({ x, y }, i) => {
    const last = points[(i + segments - 1) % segments]
    const next = points[(i + 1) % segments]
    normal.set(last.y - next.y, next.x - last.x).setLength(1.05)
    vertices.push(x - normal.x, y - normal.y, 0, x, y, 0, x + normal.x, y + normal.y, 0)
    colors.push(1, 1, 1, 0, 1, 1, 1, opacity[i], 1, 1, 1, 0)
    const a = 3 * i
    const b = 3 * ((i + 1) % segments)
    indices.push(a, b, a + 1, b, b + 1, a + 1, a + 1, b + 1, a + 2, b + 1, b + 2, a + 2)
  })
  const geometry = new THREE.BufferGeometry()
  geometry.setAttribute('position', new THREE.Float32BufferAttribute(vertices, 3))
  geometry.setAttribute('color', new THREE.Float32BufferAttribute(colors, 4))
  geometry.setIndex(indices)
  return new THREE.Mesh(geometry, material)
}
