import * as fs from 'fs'
import * as os from 'os'
import * as path from 'path'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vite-plus/test'
import {
  createIssueReportVolumeFolder,
  discardIssueReportOutput,
  finalizeSingleIssueReport,
  prepareIssueReportOutput,
} from './issueReportVolumeFiles'

vi.mock('fs', { spy: true })

const NOW = new Date(2026, 11, 25, 9, 5, 3)

let root: string

describe('专项问题包分卷输出目录', () => {
  beforeEach(() => {
    root = fs.mkdtempSync(path.join(os.tmpdir(), 'issue-report-volumes-'))
  })

  afterEach(() => {
    fs.rmSync(root, { recursive: true, force: true })
  })

  it('父目录已存在时只新建本次输出目录，避免 Windows 盘根报 EPERM', () => {
    vi.mocked(fs.mkdirSync).mockClear()
    const output = prepareIssueReportOutput(path.join(root, 'report.zip'), NOW)
    expect(fs.mkdirSync).not.toHaveBeenCalledWith(root, { recursive: true })
    expect(fs.statSync(output.folder).isDirectory()).toBe(true)
  })

  it('父目录尚不存在时能逐层创建并完成导出', () => {
    const zipPath = path.join(root, 'missing', 'nested', 'report.zip')
    const output = prepareIssueReportOutput(zipPath, NOW)
    fs.writeFileSync(output.stagedZip, 'archive')
    finalizeSingleIssueReport(output, zipPath)
    expect(fs.readFileSync(zipPath, 'utf-8')).toBe('archive')
  })

  it('分卷直接写进本次独立文件夹，已有同级同名分卷保持不变', () => {
    const zipPath = path.join(root, 'report.zip')
    const sibling = path.join(root, 'report-part01.zip')
    fs.writeFileSync(sibling, 'existing-part', 'utf-8')

    const output = prepareIssueReportOutput(zipPath, NOW)
    expect(output.folder).toBe(path.join(root, 'report-20261225-090503'))
    expect(output.stagedZip).toBe(path.join(output.folder, 'report.zip'))
    fs.writeFileSync(output.stagedZip, 'staged', 'utf-8')
    fs.writeFileSync(path.join(output.folder, 'report-part01.zip'), 'new-1', 'utf-8')
    fs.writeFileSync(path.join(output.folder, 'report-part02.zip'), 'new-2', 'utf-8')

    expect(fs.readFileSync(sibling, 'utf-8')).toBe('existing-part')
    expect(fs.readdirSync(output.folder).sort()).toEqual([
      'report-part01.zip',
      'report-part02.zip',
      'report.zip',
    ])
  })

  it('单卷导出移回所选路径并清理本次目录，已有同名分卷保持不变', () => {
    const zipPath = path.join(root, 'report.zip')
    const sibling = path.join(root, 'report-part01.zip')
    fs.writeFileSync(sibling, 'existing-part', 'utf-8')

    const output = prepareIssueReportOutput(zipPath, NOW)
    fs.writeFileSync(output.stagedZip, 'single-report', 'utf-8')

    expect(finalizeSingleIssueReport(output, zipPath)).toBe(zipPath)
    expect(fs.readFileSync(zipPath, 'utf-8')).toBe('single-report')
    expect(fs.existsSync(output.folder)).toBe(false)
    expect(fs.readFileSync(sibling, 'utf-8')).toBe('existing-part')
  })

  it('已存在同名文件夹时追加序号且不改动其中内容', () => {
    const zipPath = path.join(root, 'report.zip')
    const existing = path.join(root, 'report-20261225-090503')
    fs.mkdirSync(existing)
    fs.writeFileSync(path.join(existing, 'keep.txt'), 'keep', 'utf-8')

    const folder = createIssueReportVolumeFolder(zipPath, NOW)
    expect(folder).toBe(path.join(root, 'report-20261225-090503-2'))
    expect(fs.readdirSync(existing)).toEqual(['keep.txt'])
  })

  it('失败清理只删除本次创建的目录，不影响之前导出的分卷', () => {
    const zipPath = path.join(root, 'report.zip')
    const earlier = prepareIssueReportOutput(zipPath, NOW)
    fs.writeFileSync(path.join(earlier.folder, 'report-part01.zip'), 'earlier', 'utf-8')

    const current = prepareIssueReportOutput(zipPath, NOW)
    fs.writeFileSync(path.join(current.folder, 'report-part01.zip'), 'current', 'utf-8')
    discardIssueReportOutput(current.folder)

    expect(fs.existsSync(current.folder)).toBe(false)
    expect(fs.readFileSync(path.join(earlier.folder, 'report-part01.zip'), 'utf-8')).toBe('earlier')
  })
})
