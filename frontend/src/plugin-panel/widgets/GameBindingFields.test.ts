import { beforeEach, describe, expect, it, vi } from 'vite-plus/test'
import { createSSRApp, defineComponent, h } from 'vue'
import { renderToString } from '@vue/server-renderer'
import { createMemoryHistory, createRouter } from 'vue-router'
import { createI18n } from 'vue-i18n'
import { QueryClient, VueQueryPlugin } from '@tanstack/vue-query'
import Antd from 'ant-design-vue'
import type { GameBindingOptionsOut } from '@/api'
import type { GameBindingValue } from '@/core/games/games'
import { gameBindingDraftKey, type GameBindingDraft } from '@/core/games/useGameBinding'
import GameBindingFields from './GameBindingFields.vue'

const { updateScript, updateUser } = vi.hoisted(() => ({
  updateScript: vi.fn(),
  updateUser: vi.fn(),
}))
vi.mock('@/core/scripts/useScriptApi', () => ({ useScriptApi: () => ({ updateScript }) }))
vi.mock('@/core/scripts/useUserApi', () => ({ useUserApi: () => ({ updateUser }) }))
vi.mock('@/core/websocket/connection', () => ({
  connectionState: vi.fn(),
  onConnected: vi.fn(),
  onDisconnected: vi.fn(),
}))
vi.mock('@/core/websocket/subscriptions', () => ({
  subscribe: vi.fn(),
  unsubscribe: vi.fn(),
}))
const emptyBinding = { game_id: '-', device_id: '-' }
const unsupported = { supported: false, accountOverrideSupported: false, data: [] }
type Messages = { [key: string]: string | Messages }

async function render({
  userId,
  options,
  binding = emptyBinding,
  draft,
  immediate,
  namespace,
  messages = {},
}: {
  userId?: string
  options?: GameBindingOptionsOut
  binding?: GameBindingValue
  draft?: GameBindingDraft
  immediate?: boolean
  namespace?: string
  messages?: Messages
}) {
  const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity } } })
  if (options) client.setQueryData(['game-binding-options', 'script', userId], options)
  client.setQueryData(['game-binding', 'script', userId], { binding })
  client.setQueryData(['game-types'], { data: [{ configType: 'client' }] })
  client.setQueryData(['games'], {
    order: [{ uid: 'parent-client', type: 'client' }],
    data: { 'parent-client': { info: { name: '旧客户端' } } },
  })
  const route = { component: GameBindingFields }
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { ...route, path: '/scripts/:scriptId' },
      { ...route, path: '/scripts/:scriptId/users/:userId' },
      { ...route, path: '/games' },
    ],
  })
  await router.push(userId ? `/scripts/script/users/${userId}` : '/scripts/script')
  const app = createSSRApp(() => h(GameBindingFields, { scriptId: 'script', namespace, immediate }))
  if (draft) app.provide(gameBindingDraftKey, draft)
  app.use(router)
  app.use(Antd)
  app.use(VueQueryPlugin, { queryClient: client })
  app.use(
    createI18n({
      legacy: false,
      locale: 'en',
      messages: { en: messages },
      missingWarn: false,
      fallbackWarn: false,
    })
  )
  const controls: Record<string, { attrs: Record<string, unknown>; trigger: () => void }> = {}
  for (const name of ['a-switch', 'a-button']) {
    app.component(
      name,
      defineComponent({
        inheritAttrs: false,
        setup(_, { attrs, emit, slots }) {
          controls[name] = {
            attrs,
            trigger: () => (name === 'a-switch' ? emit('change', false) : emit('click')),
          }
          return () => h('button', slots.default?.())
        },
      })
    )
  }
  const selects: Array<{ attrs: Record<string, unknown>; change: (value: string) => void }> = []
  app.component(
    'a-select',
    defineComponent({
      inheritAttrs: false,
      setup(_, { attrs, emit, slots }) {
        selects.push({
          attrs,
          change: value => emit('change', 'label-in-value' in attrs ? { value } : value),
        })
        return () => h('select', slots.default?.())
      },
    })
  )
  app.component(
    'a-select-option',
    defineComponent({
      setup(_, { slots }) {
        return () => h('option', slots.default?.())
      },
    })
  )
  const html = await renderToString(app)
  return { html, controls, selects }
}

beforeEach(() => {
  updateScript.mockReset().mockResolvedValue(true)
  updateUser.mockReset().mockResolvedValue(true)
})

describe('游戏绑定显示和清理', () => {
  it('使用专项词条声明目标、实例和分组名称，缺失时沿用宿主词条', async () => {
    const { html } = await render({
      options: { supported: true, data: [] },
      namespace: 'plugins.sample.config',
      messages: {
        plugins: {
          sample: {
            config: {
              game: {
                label: 'Emulator settings',
                game_id: { label: 'Emulator' },
                device_id: { label: 'Instance', placeholder: 'Select an instance' },
              },
            },
          },
        },
      },
    })
    expect(html).toContain('Emulator settings')
    expect(html).toContain('Emulator')
    expect(html).toContain('Instance')
    expect(html).toContain('Select an instance')
    expect(html).not.toContain('core.games.defaultBinding')
    expect(html).not.toContain('core.games.selectDevice')
  })
  it('编辑页使用同一份绑定草稿，切换目标清空旧设备，未迁移面板仍立即保存', async () => {
    const draft: GameBindingDraft = {
      value: { game_id: 'old', device_id: 'old-device' },
      supported: true,
      disabled: false,
      deviceDisabled: false,
      update: vi.fn(),
    }
    const options = { supported: true, data: [{ value: 'new', label: 'new' }] }
    const editor = await render({ draft, options })
    expect(editor.selects[0]!.attrs.value).toMatchObject({ value: 'old' })
    editor.selects[0]!.change('new')
    expect(draft.update).toHaveBeenCalledExactlyOnceWith({ game_id: 'new', device_id: '-' })
    expect(updateScript).not.toHaveBeenCalled()
    const legacy = await render({ draft, options, immediate: true })
    legacy.selects[0]!.change('new')
    await vi.waitFor(() =>
      expect(updateScript).toHaveBeenCalledWith('script', {
        game: { game_id: 'new', device_id: '-' },
      })
    )
    expect(draft.update).toHaveBeenCalledOnce()
  })

  it('等待能力响应期间保留托管绑定区，确认不支持后隐藏空绑定', async () => {
    expect((await render({})).html).toContain('core.games.defaultBinding')
    expect((await render({ options: unsupported })).html).not.toContain('core.games.defaultBinding')
  })

  it('编辑器已启用游戏绑定时不因旧选项缓存隐藏选择区', async () => {
    const draft: GameBindingDraft = {
      value: emptyBinding,
      supported: true,
      disabled: false,
      deviceDisabled: true,
      update: vi.fn(),
    }
    expect((await render({ draft, options: unsupported })).html).toContain(
      'core.games.defaultBinding'
    )
    expect(
      (
        await render({
          draft: { ...draft, supported: false },
          options: { supported: true, data: [] },
        })
      ).html
    ).not.toContain('core.games.defaultBinding')
  })

  it('账号仍有旧目标时显示告警，使用与托管相同的清除入口复位', async () => {
    const { html, controls } = await render({
      userId: 'user',
      options: { supported: true, accountOverrideSupported: false, data: [] },
      binding: { game_id: 'old-target', device_id: 'old-device' },
    })
    expect(html).toContain('core.games.bindingUnsupported')
    expect(controls['a-switch']).toBeUndefined()
    expect(html).toContain('core.edit.clear')
    controls['a-button']!.trigger()
    await vi.waitFor(() =>
      expect(updateUser).toHaveBeenCalledWith('script', 'user', { game: emptyBinding })
    )
  })

  it.each(['-', '@parent', 'emulator'])('账号直接在同一个选择框切换到 %s', async value => {
    const { html, controls, selects } = await render({
      userId: 'user',
      options: {
        supported: true,
        data: [
          { value: '@parent', label: '@parent' },
          { value: 'emulator', label: 'Emulator' },
        ],
      },
    })
    expect(controls['a-switch']).toBeUndefined()
    expect(html).toContain('core.games.noTarget')
    expect(html).toContain('core.games.inheritHint')
    expect(html).toContain('Emulator')
    selects[0]!.change(value)
    await vi.waitFor(() =>
      expect(updateUser).toHaveBeenCalledWith('script', 'user', {
        game: { game_id: value, device_id: '-' },
      })
    )
  })

  it('已排除的账号目标只回显名称，仍可改为继承托管', async () => {
    const { html, selects } = await render({
      userId: 'user',
      binding: { game_id: 'parent-client', device_id: '-' },
      options: { supported: true, data: [{ value: '@parent', label: '@parent' }] },
    })
    expect(selects[0]!.attrs.value).toEqual({ value: 'parent-client', label: '旧客户端' })
    expect(html).not.toContain('旧客户端')
    expect(selects[1]!.attrs.disabled).toBe(true)
    expect(updateUser).not.toHaveBeenCalled()
    selects[0]!.change('@parent')
    await vi.waitFor(() =>
      expect(updateUser).toHaveBeenCalledWith('script', 'user', {
        game: { game_id: '@parent', device_id: '-' },
      })
    )
  })

  it('已选目标类型不一致时只提示，不清空绑定', async () => {
    const { html } = await render({
      options: {
        supported: true,
        accountOverrideSupported: true,
        data: [{ value: 'client-target', label: '客户端', warning: '类型不一致提示' }],
      },
      binding: { game_id: 'client-target', device_id: '-' },
    })
    expect(html).toMatch(/ant-alert-warning[^]*?ant-alert-message[^>]*>类型不一致提示</)
    // 只是提示，绑定照常可用，不提供清空入口
    expect(html).not.toContain('core.edit.clear')
    expect(updateScript).not.toHaveBeenCalled()
  })

  it('托管只剩不可用原因时仍可清除旧绑定', async () => {
    const { html, controls } = await render({
      options: unsupported,
      binding: { ...emptyBinding, unavailable_reason: '旧目标不可用' },
    })
    expect(html).toContain('旧目标不可用')
    expect(html).toContain('core.edit.clear')
    controls['a-button']!.trigger()
    await vi.waitFor(() =>
      expect(updateScript).toHaveBeenCalledWith('script', { game: emptyBinding })
    )
  })

  it('账号未选择时不显示隐式继承，显式继承时隐藏设备选择', async () => {
    const empty = await render({ userId: 'user', options: { supported: true, data: [] } })
    expect(empty.html).toContain('core.games.noTarget')
    expect(empty.html).not.toContain('core.games.inheritHint')
    expect(empty.html).toContain('core.games.selectDevice')
    expect(empty.controls['a-switch']).toBeUndefined()
    const inherited = await render({
      userId: 'user',
      options: { supported: true, data: [{ value: '@parent', label: '@parent' }] },
      binding: { game_id: '@parent', device_id: '-' },
    })
    expect(inherited.html).toContain('core.games.inheritHint')
    expect(inherited.html).not.toContain('core.games.selectDevice')
    expect(updateUser).not.toHaveBeenCalled()
  })
})
