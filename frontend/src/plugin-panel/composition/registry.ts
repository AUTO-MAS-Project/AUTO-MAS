import type { Component, InjectionKey } from 'vue'
import type { PluginPanelContext } from '../contract'

export type RegisteredEntry =
  | { kind: 'control'; component: Component }
  | { kind: 'block'; component: Component }

export interface PanelRegistry {
  register(name: string, entry: RegisteredEntry): void
  registerControl(name: string, component: Component): void
  registerBlock(name: string, component: Component): void
  resolve(name: string): RegisteredEntry | undefined
  resolveControl(name: string): Component | undefined
  resolveBlock(name: string): Component | undefined
  has(name: string): boolean
  names(): string[]
  /** 创建子注册表，继承当前注册表内容且不污染父级。 */
  extend(): PanelRegistry
}

const NAME_PATTERN = /^[a-z0-9][a-z0-9:._-]{0,95}$/

export const PANEL_REGISTRY_KEY: InjectionKey<PanelRegistry> = Symbol('masPanelRegistry')
export const PANEL_CONTEXT_KEY: InjectionKey<PluginPanelContext> = Symbol('masPanelContext')

export function createPanelRegistry(parent?: PanelRegistry): PanelRegistry {
  const entries = new Map<string, RegisteredEntry>()

  const assertName = (name: string) => {
    if (!NAME_PATTERN.test(name)) {
      throw new Error(`[PanelRegistry] 非法组件名: "${name}"`)
    }
  }

  const registry: PanelRegistry = {
    register(name, entry) {
      assertName(name)
      entries.set(name, entry)
    },
    registerControl(name, component) {
      registry.register(name, { kind: 'control', component })
    },
    registerBlock(name, component) {
      registry.register(name, { kind: 'block', component })
    },
    resolve(name) {
      return entries.get(name) ?? parent?.resolve(name)
    },
    resolveControl(name) {
      const entry = registry.resolve(name)
      return entry?.kind === 'control' ? entry.component : undefined
    },
    resolveBlock(name) {
      const entry = registry.resolve(name)
      return entry?.kind === 'block' ? entry.component : undefined
    },
    has(name) {
      return entries.has(name) || Boolean(parent?.has(name))
    },
    names() {
      const all = new Set(parent?.names() ?? [])
      for (const name of entries.keys()) all.add(name)
      return [...all]
    },
    extend() {
      return createPanelRegistry(registry)
    },
  }

  return registry
}

/** 预置宿主全部公开 Block 的默认组件注册表（宿主与插件平等注册、按名调度）。 */
export function createHostRegistry(blocks: Record<string, Component>): PanelRegistry {
  const registry = createPanelRegistry()
  for (const [name, component] of Object.entries(blocks)) {
    registry.registerBlock(name, component)
  }
  return registry
}
