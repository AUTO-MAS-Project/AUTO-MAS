import * as fs from 'fs'
import * as os from 'os'
import * as path from 'path'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vite-plus/test'
import { createIssueReportVolumeFolder, writeArchiveVolumes } from './issueReportVolumeFiles'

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

  it('单卷只需写文件，不能创建子目录时也能保存且不改动已有文件', async () => {
    const zipPath = path.join(root, 'report.zip')
    const sibling = path.join(root, 'report-part01.zip')
    fs.writeFileSync(sibling, 'previous')
    fs.writeFileSync(zipPath + '.tmp', 'unrelated')
    vi.mocked(fs.mkdirSync).mockImplementation(() => {
      throw new Error('mkdir not allowed')
    })
    try {
      expect(await writeArchiveVolumes(zipPath, [Buffer.from('archive')])).toEqual([zipPath])
    } finally {
      vi.mocked(fs.mkdirSync).mockRestore()
    }
    expect(fs.readFileSync(zipPath, 'utf8')).toBe('archive')
    expect(fs.readFileSync(sibling, 'utf8')).toBe('previous')
    expect(fs.readFileSync(zipPath + '.tmp', 'utf8')).toBe('unrelated')
  })

  it('父目录尚不存在时能逐层创建并完成导出', async () => {
    const zipPath = path.join(root, 'missing', 'nested', 'report.zip')
    await writeArchiveVolumes(zipPath, [Buffer.from('archive')])
    expect(fs.readFileSync(zipPath, 'utf8')).toBe('archive')
  })

  it('同名多卷导出各自隔离且不改动已有分卷', async () => {
    const files = ['report-part01.zip', 'report-part02.zip'].map(name => path.join(root, name))
    fs.writeFileSync(files[0], 'existing')
    const original = await writeArchiveVolumes(path.join(root, 'report.zip'), [
      Buffer.from('a'),
      Buffer.from('b'),
    ])
    const newer = await writeArchiveVolumes(path.join(root, 'report.zip'), [
      Buffer.from('c'),
      Buffer.from('d'),
    ])
    expect(path.dirname(newer[0])).not.toBe(path.dirname(original[0]))
    expect(path.dirname(original[0])).toBe(path.dirname(original[1]))
    expect(fs.readFileSync(files[0], 'utf8')).toBe('existing')
    expect(fs.readFileSync(original[0], 'utf8')).toBe('a')
    expect(fs.readFileSync(newer[0], 'utf8')).toBe('c')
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
})
