import type { MeshBasicMaterial } from 'three'

/** 同一张卡片在一次绘制内混合两张贴图，不叠第二张半透明平面。 */
export function enableIconBlend(material: MeshBasicMaterial) {
  const secondaryMap = { value: material.map }
  const secondaryWeight = { value: 0 }
  material.onBeforeCompile = shader => {
    shader.uniforms.secondaryMap = secondaryMap
    shader.uniforms.secondaryWeight = secondaryWeight
    shader.fragmentShader = `
      uniform sampler2D secondaryMap;
      uniform float secondaryWeight;
      ${shader.fragmentShader}
    `.replace(
      '#include <map_fragment>',
      `vec4 icon = texture2D(map, vMapUv);
      if (secondaryWeight > 0.0) {
        vec4 other = texture2D(secondaryMap, vMapUv);
        // 预乘透明度后插值，再还原为基础材质使用的直通颜色，避免透明边缘发黑。
        vec3 rgb = mix(icon.rgb * icon.a, other.rgb * other.a, secondaryWeight);
        icon.a = mix(icon.a, other.a, secondaryWeight);
        icon.rgb = rgb / max(icon.a, 0.00001);
      }
      diffuseColor *= icon;`
    )
  }
  return { secondaryMap, secondaryWeight }
}
