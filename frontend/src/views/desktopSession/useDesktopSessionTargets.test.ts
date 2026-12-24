import { afterEach, describe, expect, it, vi } from 'vite-plus/test'
import { effectScope, nextTick, reactive } from 'vue'
import { PowerSignal, type GlobalConfig } from '@/api'
import type { TaskTargetSnapshot } from '@/shared/composables/useTaskOptions'
import type { FrontendConfig } from '@/shared/utils/config'

const mocks = vi.hoisted(() => ({
  snapshot: vi.fn(),
  getConfig: vi.fn(),
  saveConfig: vi.fn(),
}))
vi.mock('@/shared/composables/useTaskOptions', () => ({ fetchTaskTargetSnapshot: mocks.snapshot }))
vi.mock('@/shared/utils/config', () => ({
  getConfig: mocks.getConfig,
  saveConfig: mocks.saveConfig,
}))
import { useDesktopSessionTargets } from './useDesktopSessionTargets'

const id = (n: number) => `00000000-0000-4000-8000-${n.toString().padStart(12, '0')}`
const QUEUE = id(1)
const POWER_QUEUE = id(2)
const SCRIPT = id(3)
const UNSUPPORTED = id(4)
const DETACHED = id(5)
const DELETED = id(6)

const snapshot: TaskTargetSnapshot = {
  targets: [
    { value: QUEUE, name: 'Q', label: '', kind: 'queue', afterAccomplish: PowerSignal.NO_ACTION },
    {
      value: POWER_QUEUE,
      name: 'P',
      label: '',
      kind: 'queue',
      afterAccomplish: PowerSignal.SHUTDOWN,
    },
    { value: SCRIPT, name: 'S', label: '', kind: 'script' },
    { value: UNSUPPORTED, name: 'U', label: '', kind: 'script' },
  ],
}

const scopes: ReturnType<typeof effectScope>[] = []
afterEach(() => {
  scopes.splice(0).forEach(scope => scope.stop())
  vi.clearAllMocks()
})

type ListKey = 'StartOnOpen'
type Lists = Partial<Record<ListKey, string[]>>

function setup(
  options: {
    startOnOpen?: string[]
    config?: Partial<FrontendConfig>
    save?: (changes: Lists) => boolean
  } = {}
) {
  const settings = reactive<GlobalConfig>({
    DesktopSession: { StartOnOpen: options.startOnOpen ?? [] },
  })
  // 与设置页的一笔保存一致：成功才把这次改动的清单一起写回，失败时都不动。
  const save = vi.fn(async (_category: string, changes: Lists) => {
    const ok = options.save?.(changes) ?? true
    if (ok) Object.assign(settings.DesktopSession!, changes)
    return ok
  })
  const rejected = vi.fn()
  mocks.snapshot.mockResolvedValue(snapshot)
  mocks.getConfig.mockResolvedValue({
    desktopSessionQueueIds: [],
    desktopSessionStartOnOpenMigrated: true,
    ...options.config,
  })
  mocks.saveConfig.mockResolvedValue(undefined)
  const scope = effectScope()
  scopes.push(scope)
  const card = scope.run(() =>
    useDesktopSessionTargets({
      settings: () => settings,
      save: save as never,
      onLoadFailed: vi.fn(),
    })
  )!
  return { card, save, rejected, settings }
}

const settle = async () => {
  for (let i = 0; i < 5; i++) {
    await Promise.resolve()
    await nextTick()
  }
}

const saved = (save: ReturnType<typeof setup>['save']) => save.mock.calls.map(call => call[1])
describe('临时分身清单', () => {
  it('不读取或覆盖旧的托管默认，允许带电源动作的队列，能力由派发时确认', async () => {
    const { card, save } = setup({ startOnOpen: [DETACHED] })
    await card.load()
    expect(card.launchIds.value).toEqual([])
    expect(card.rows.value[0].issue).toBe('targetMissing')
    expect(await card.add(POWER_QUEUE)).toBe(true)
    expect(await card.add(UNSUPPORTED)).toBe(true)
    expect(await card.add(UNSUPPORTED)).toBe(false)
    await card.remove(DETACHED)
    expect(card.launchIds.value).toEqual([POWER_QUEUE, UNSUPPORTED])
    expect(saved(save).every(changes => !('Targets' in changes))).toBe(true)
  })

  it.each([true, false])('旧卡片选择迁移仅在保存成功后标记完成 %s', async ok => {
    const { card } = setup({
      startOnOpen: [QUEUE],
      config: {
        desktopSessionStartOnOpenMigrated: false,
        desktopSessionQueueIds: [SCRIPT, DELETED],
      },
      save: () => ok,
    })
    await card.load()
    await settle()
    expect(card.startOnOpen.value).toEqual(ok ? [QUEUE, SCRIPT] : [QUEUE])
    expect(mocks.saveConfig).toHaveBeenCalledTimes(ok ? 1 : 0)
  })
  it('保存期间拒绝第二笔操作，失败回到原清单', async () => {
    const { card } = setup({ save: () => false })
    await card.load()
    const first = card.add(SCRIPT)
    expect(await card.add(QUEUE)).toBe(false)
    expect(await first).toBe(false)
    expect(card.rows.value).toEqual([])
  })
})
