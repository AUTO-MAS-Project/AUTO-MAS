// @vitest-environment vue-client
import { describe, expect, it, vi } from 'vite-plus/test'
import { defineComponent, h, ref } from 'vue'
import type { HistoryDropSummary } from '@/api'
import { fire, testView } from '../../../../tests/vueRenderer'
import DropSummaryList from './DropSummaryList.vue'

vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }))

const summary: HistoryDropSummary[] = [
  {
    item: '龙门币',
    count: 2700,
    by_stage: { '1-7': 700, 'CE-6': 800 },
    by_script: { 'MAA-1': 1500, bgi: 1200 },
  },
  { item: '固源岩', count: 3, by_stage: { '1-7': 3 }, by_script: { 'MAA-1': 3 } },
  { item: '基础作战记录', count: 2, by_script: { bgi: 2 } },
]

const mountList = (props: { summary: HistoryDropSummary[]; variant?: 'card' | 'popover' }) =>
  testView(defineComponent({ setup: () => () => h(DropSummaryList, props) }))

describe('DropSummaryList', () => {
  it('默认按数量降序展示合并后的物品与总数', () => {
    const view = mountList({ summary })
    view.stub({ 'a-select': 'select' })
    view.mount()
    const names = view.all().filter(el => el.props.class === 'drop-summary-name').map(el => el.text)
    const counts = view.all().filter(el => el.props.class === 'drop-summary-count').map(el => el.text)
    expect(names).toEqual(['龙门币', '固源岩', '基础作战记录'])
    expect(counts).toEqual(['×2700', '×3', '×2'])
    view.app.unmount()
  })

  it('存在多个托管时提供筛选，选中后只保留该托管数量', async () => {
    const view = mountList({ summary })
    view.stub({ 'a-select': 'select' })
    view.mount()
    const select = view.find('select')!
    expect(select).toBeDefined()
    expect(select.props.options).toEqual([
      { value: '', label: 'core.history.stats.allScripts' },
      { value: 'bgi', label: 'bgi' },
      { value: 'MAA-1', label: 'MAA-1' },
    ])
    await fire(select, 'onChange', 'bgi')
    const counts = view.all().filter(el => el.props.class === 'drop-summary-count').map(el => el.text)
    expect(counts).toEqual(['×1200', '×2'])
    view.app.unmount()
  })

  it('切换分组后清除不再适用的托管筛选，避免隐藏真实掉落', async () => {
    const current = ref<HistoryDropSummary[]>(summary)
    const view = testView(
      defineComponent({
        setup: () => () => h(DropSummaryList, { summary: current.value }),
      })
    )
    view.stub({ 'a-select': 'select' })
    view.mount()
    await fire(view.find('select')!, 'onChange', 'bgi')
    expect(
      view.all().filter(el => el.props.class === 'drop-summary-count').map(el => el.text)
    ).toEqual(['×1200', '×2'])

    // 切到只有 MAA-1 的全新分组：旧筛选 bgi 失效，筛选器隐藏且应显示全部命中
    current.value = [
      {
        item: '固源岩',
        count: 3,
        by_stage: { '1-7': 3 },
        by_script: { 'MAA-1': 3 },
      },
    ]
    await expect
      .poll(() =>
        view.all().filter(el => el.props.class === 'drop-summary-count').map(el => el.text)
      )
      .toEqual(['×3'])
    expect(view.find('select')).toBeUndefined()
    view.app.unmount()
  })

  it('悬停标题写明来源关卡与托管', () => {
    const view = mountList({ summary })
    view.stub({ 'a-select': 'select' })
    view.mount()
    const first = view.all().find(el => el.props.class === 'drop-summary-item')!
    expect(first.props.title).toContain('core.history.stats.byStage: 1-7 ×700, CE-6 ×800')
    expect(first.props.title).toContain('core.history.stats.byScript: MAA-1 ×1500, bgi ×1200')
    view.app.unmount()
  })
})
