// @vitest-environment vue-client
import { afterEach, expect, it, vi } from 'vite-plus/test'
import { defineComponent, h, nextTick } from 'vue'
import { VueQueryPlugin } from '@tanstack/vue-query'
import { queryClient } from '@/services/queryClient'
import { deferred, fire, testView } from '../../../tests/vueRenderer'

const { getPlans, message } = vi.hoisted(() => ({
  getPlans: vi.fn(),
  message: { warning: vi.fn(), error: vi.fn() },
}))
vi.mock('@/i18n', () => ({ translate: (key: string) => key }))
vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }))
vi.mock('vue-router', () => ({
  useRoute: () => ({ query: {} }),
  useRouter: () => ({ beforeResolve: () => () => {} }),
}))
vi.mock('ant-design-vue', () => ({ message }))
vi.mock('@/services/websocket/connection', () => ({}))
vi.mock('@/services/websocket/subscriptions', () => ({}))
vi.mock('@/composables/usePluginScriptTypes', () => ({
  fetchPluginScriptTypes: async () => ({}),
  usePluginRegistry: () => ({ data: { value: undefined } }),
}))
vi.mock('@/composables/usePlanApi', () => ({
  usePlanApi: () => ({ getPlans, updatePlan: async () => {} }),
}))
vi.mock('./components/PlanHeader.vue', () => ({ default: () => null }))
vi.mock('./components/PlanEditorBody.vue', () => ({
  default: defineComponent((_, { expose }) => {
    expose({ beforeLeave: () => true })
    return () => h('editor')
  }),
}))

afterEach(() => {
  queryClient.clear()
  vi.unstubAllGlobals()
  vi.resetAllMocks()
})

function plans(...ids: string[]) {
  return {
    code: 200,
    index: ids.map(uid => ({ uid, type: 'UniversalPlanConfig' })),
    data: Object.fromEntries(ids.map(id => [id, { Info: { Name: id } }])),
  }
}

async function mount() {
  vi.stubGlobal('window', { electronAPI: { getLogger: () => ({ info: vi.fn(), error: vi.fn() }) } })
  getPlans.mockResolvedValueOnce(plans('A', 'B', 'C'))
  const view = testView((await import('./index.vue')).default)
  view.stub({ ASpin: 'spin', AButton: 'button' })
  view.app.component(
    'NoData',
    defineComponent(
      (_, { slots }) =>
        () =>
          h('empty', slots.description?.())
    )
  )
  view.app.use(VueQueryPlugin, { queryClient })
  view.mount()
  const editor = () => {
    const props = view.find('editor')!.props
    return {
      planId: props['plan-id'],
      planList: props['plan-list'],
      tableData: props['table-data'],
      changeField: props['change-field'] as (
        path: string,
        value: string,
        reload: boolean
      ) => Promise<boolean>,
    }
  }
  await vi.waitFor(() => expect(editor().planId).toBe('A'))
  const reload = () => editor().changeField('Info.Mode', 'ALL', true)
  return { view, editor, reload }
}

it('refreshes the list after missing detail and picks a surviving plan', async () => {
  const { view, editor, reload } = await mount()
  try {
    getPlans.mockResolvedValueOnce({ code: 404, data: {} }).mockResolvedValueOnce(plans('C'))
    await reload()
    await nextTick()
    expect(editor().planId).toBe('C')
    expect(message.warning).toHaveBeenCalledWith('core.plan.toast.notFound')
    getPlans.mockResolvedValueOnce({ code: 404, data: {} }).mockResolvedValueOnce(plans())
    await reload()
    await nextTick()
    expect(view.find('empty')).toBeDefined()
    expect(view.text()).toContain('core.plan.emptyTitle')
  } finally {
    view.app.unmount()
  }
})

it('offers a retry when no alternatives are known and the server list is unavailable', async () => {
  const { view, editor, reload } = await mount()
  try {
    getPlans.mockResolvedValueOnce({ code: 404, data: {} }).mockResolvedValueOnce(plans('C'))
    await reload()
    await nextTick()
    getPlans
      .mockResolvedValueOnce({ code: 404, data: {} })
      .mockResolvedValueOnce({ code: 500, data: {} })
    await reload()
    await nextTick()
    expect(view.text()).not.toContain('core.plan.emptyTitle')
    expect(message.error).toHaveBeenCalledOnce()
    getPlans.mockRejectedValueOnce(new Error('offline'))
    await queryClient.refetchQueries({ queryKey: ['config', 'plans'] })
    expect(message.error).toHaveBeenCalledOnce()
    getPlans.mockRejectedValueOnce(new Error('offline'))
    await fire(view.find('button', 'core.common.retry')!, 'onClick')
    await vi.waitFor(() => expect(message.error).toHaveBeenCalledTimes(2))
    await vi.waitFor(() => expect(queryClient.isFetching()).toBe(0))
    getPlans.mockResolvedValueOnce(plans('D'))
    await fire(view.find('button', 'core.common.retry')!, 'onClick')
    await vi.waitFor(() => expect(editor().planId).toBe('D'))
  } finally {
    view.app.unmount()
  }
})

it('keeps known alternatives if the refresh after a missing detail fails', async () => {
  const { view, editor, reload } = await mount()
  try {
    getPlans
      .mockResolvedValueOnce({ code: 404, data: {} })
      .mockRejectedValueOnce(new Error('offline'))
    await reload()
    await nextTick()
    expect(editor().planId).toBe('B')
    expect(editor().planList).toMatchObject([{ id: 'B' }, { id: 'C' }])
    expect(message.error).toHaveBeenCalledWith('core.plan.toast.fetchFailed')
  } finally {
    view.app.unmount()
  }
})

it('keeps cached detail on unrelated errors and ignores late missing responses after switching', async () => {
  const { view, editor, reload } = await mount()
  try {
    getPlans.mockResolvedValueOnce({ code: 500, data: {} })
    await reload()
    await nextTick()
    expect(editor().tableData).toMatchObject({ Info: { Name: 'A' } })
    expect(message.error).toHaveBeenCalledWith('core.plan.toast.fetchFailed')
    const request = deferred<{ code: number; data: object }>()
    getPlans.mockReturnValueOnce(request.promise)
    const pending = reload()
    await vi.waitFor(() => expect(getPlans).toHaveBeenLastCalledWith('A'))
    await fire(view.find('editor')!, 'onSelect', 'C')
    await vi.waitFor(() => expect(editor().planId).toBe('C'))
    request.resolve({ code: 404, data: {} })
    await pending
    expect(editor().planId).toBe('C')
    expect(message.warning).not.toHaveBeenCalled()
  } finally {
    view.app.unmount()
  }
})
