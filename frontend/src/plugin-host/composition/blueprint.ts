/**
 * 页面蓝图（纯数据指令）：只描述“摆什么、什么顺序、绑哪组/哪字段、静态显隐与列宽”。
 * 禁止在蓝图中加入表达式、循环或事件逻辑；复杂交互由注册进组件池的 Vue 组件承担。
 */
export interface BlueprintNode {
  /** 组件池中的组件名（宿主与插件平等，无来源区分） */
  use: string
  /** 可选稳定 key（省略时按 use 与下标生成） */
  key?: string
  /** 绑定的配置分组 */
  group?: string
  /** 绑定的配置字段（配合 group 供字段级控件使用） */
  field?: string
  /** 静态显示条件：分组.字段 → 允许值列表（严格按原始类型比较） */
  showWhen?: Record<string, Array<string | number | boolean>>
  /** 24 格列宽覆盖（1..24） */
  span?: number
  /** 透传给目标组件的额外静态 props */
  props?: Record<string, unknown>
}

export function evaluateShowWhen(
  rule: Record<string, Array<string | number | boolean>> | undefined,
  values: Record<string, Record<string, unknown>>
): boolean {
  if (!rule) return true
  return Object.entries(rule).every(([path, allowed]) => {
    const [group, field] = path.split('.')
    const current = values[group]?.[field]
    return allowed.some(value => value === current)
  })
}

/** 把传统声明式分组列表转换成等价的默认蓝图指令。 */
export function buildDefaultBlueprint(groupNames: string[]): BlueprintNode[] {
  return groupNames.map(name => ({
    use: 'declarative-group',
    key: `group:${name}`,
    props: { groups: [name] },
  }))
}

/** 把传统整页插件组件表达为单节点蓝图指令。 */
export function singlePageBlueprint(use: string, props?: Record<string, unknown>): BlueprintNode[] {
  return [{ use, key: `page:${use}`, ...(props && { props }) }]
}
