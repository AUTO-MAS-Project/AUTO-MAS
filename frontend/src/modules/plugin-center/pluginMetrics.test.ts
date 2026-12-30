import { expect, it } from 'vite-plus/test'
import {
  byteProgressOf,
  byteProgressOfValues,
  formatBytes,
  formatDownloadCount,
  formatDownloadedBytes,
  stageElapsedPercent,
  stageProgressOf,
  stageProgressRangeOf,
} from './pluginMetrics'

it('仅将带 item 的下载类阶段视为真实下载字节进度', () => {
  expect(
    byteProgressOf({
      stage: 'dependencies.sync',
      current: 500,
      total: 1000,
      item: 'plugin.whl',
    })
  ).toEqual({ current: 500, total: 1000, percent: 50 })
  expect(byteProgressOf({ stage: 'python.install', current: 1, total: 2, item: 'tool' })).toEqual({
    current: 1,
    total: 2,
    percent: 50,
  })
  expect(byteProgressOf({ stage: 'uv.download', current: 1, total: 2, item: 'uv.exe' })).toEqual({
    current: 1,
    total: 2,
    percent: 50,
  })
  expect(
    byteProgressOf({
      stage: 'candidate.prepare',
      current: 10_000_000,
      total: 143_023_892,
      item: 'opencv_python-4.12.0.88-cp37-abi3-win_amd64.whl',
    })
  ).toEqual({ current: 10_000_000, total: 143_023_892, percent: 7 })
  expect(byteProgressOf({ stage: 'dependencies.sync', current: 500, total: 1000 })).toBeNull()
  expect(
    byteProgressOf({ stage: 'network.probe', current: 1, total: 2, item: 'aliyun' })
  ).toBeNull()
  expect(
    byteProgressOf({ stage: 'candidate.solve', current: 1, total: 2, item: 'solver' })
  ).toBeNull()
  expect(byteProgressOf({ current: 500, total: 1000, item: 'plugin.whl' })).toBeNull()
  expect(byteProgressOf(null)).toBeNull()
})

it('字节进度会夹紧越界值并忽略非法总量', () => {
  expect(byteProgressOfValues(120, 100)).toEqual({ current: 100, total: 100, percent: 100 })
  expect(byteProgressOfValues(-10, 100)).toEqual({ current: 0, total: 100, percent: 0 })
  expect(byteProgressOfValues(10, 0)).toBeNull()
  expect(byteProgressOfValues(10, Number.NaN)).toBeNull()
})

it('格式化字节大小与实际已下载大小文本', () => {
  expect(formatBytes(0)).toBe('0 B')
  expect(formatBytes(1023)).toBe('1023 B')
  expect(formatBytes(41125)).toBe('40.2 KB')
  expect(formatBytes(178725)).toBe('175 KB')
  expect(formatBytes(1258291)).toBe('1.2 MB')
  expect(formatDownloadedBytes(75000)).toBe('73.2 KB')
  expect(formatDownloadedBytes(10)).toBe('10 B')
  expect(formatDownloadedBytes(undefined)).toBeNull()
  expect(formatDownloadedBytes(-1)).toBeNull()
})

it('没有字节进度时按真实安装阶段映射整体百分比', () => {
  expect(stageProgressOf('planning', '正在生成本批插件预览')).toBe(2)
  expect(stageProgressOf('planning', '正在核对发行清单和插件撤包状态')).toBe(4)
  expect(stageProgressOf('planning', '正在联合检查插件依赖')).toBe(6)
  expect(stageProgressOf('applying', '正在确认现役环境未变化')).toBe(10)
  expect(stageProgressOf('applying', '正在准备并核验候选环境')).toBe(12)
  expect(stageProgressOf('handoff', '正在刷盘并保存本批数据备份')).toBe(72)
  expect(stageProgressOf('handoff', '正在受控停止旧后端')).toBe(78)
  expect(stageProgressOf('handoff', '正在验证插件加载、配置迁移和业务启动')).toBe(95)
  expect(stageProgressOf('done', '完成')).toBeNull()
  const prepare = stageProgressRangeOf('applying', '正在准备并核验候选环境')
  expect(prepare).toEqual({ from: 12, to: 70, expectedMs: 4500 })
  expect(prepare && Math.round(stageElapsedPercent(prepare, 0))).toBe(12)
  expect(prepare && Math.round(stageElapsedPercent(prepare, 2250))).toBe(41)
  expect(prepare && Math.round(stageElapsedPercent(prepare, 9000))).toBe(70)
  expect(stageProgressRangeOf('handoff', '正在刷盘并保存本批数据备份')?.from).toBe(72)
})

it('下载次数按语言加千分位并过滤非法值', () => {
  expect(formatDownloadCount(1433, 'en-US')).toBe('1,433')
  expect(formatDownloadCount(0, 'zh-CN')).toBe('0')
  expect(formatDownloadCount(null, 'zh-CN')).toBeNull()
  expect(formatDownloadCount(-1, 'zh-CN')).toBeNull()
})
