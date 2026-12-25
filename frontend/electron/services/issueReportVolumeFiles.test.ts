import * as fs from 'fs'
import * as os from 'os'
import * as path from 'path'
import { afterEach, beforeEach, describe, expect, it } from 'vite-plus/test'
import { createIssueReportVolumeFolder, moveIssueReportVolumes } from './issueReportVolumeFiles'

const NOW = new Date(2026, 11, 25, 9, 5, 3)

let root: string

function writeVolume(name: string, content = name): string {
  const target = path.join(root, name)
  fs.writeFileSync(target, content, 'utf-8')
  return target
}

describe('专项问题包分卷输出目录', () => {
  beforeEach(() => {
    root = fs.mkdtempSync(path.join(os.tmpdir(), 'issue-report-volumes-'))
  })

  afterEach(() => {
    fs.rmSync(root, { recursive: true, force: true })
  })

  it('每次分卷创建独立时间戳文件夹，同名导出不会混入旧分卷', () => {
    const zipPath = path.join(root, 'report.zip')
    const firstFolder = createIssueReportVolumeFolder(zipPath, NOW)
    expect(firstFolder).toBe(path.join(root, 'report-20261225-090503'))
    const firstVolumes = [1, 2, 3].map(index =>
      writeVolume(`report-part0${index}.zip`, `first-${index}`)
    )
    const firstMoved = moveIssueReportVolumes(firstVolumes, firstFolder)
    expect(firstMoved.map(volume => path.basename(volume))).toEqual([
      'report-part01.zip',
      'report-part02.zip',
      'report-part03.zip',
    ])
    expect(fs.readdirSync(firstFolder)).toHaveLength(3)

    // 同一秒内再次导出同名问题包：使用新文件夹，旧分卷原样保留
    const secondFolder = createIssueReportVolumeFolder(zipPath, NOW)
    expect(secondFolder).toBe(path.join(root, 'report-20261225-090503-2'))
    const secondVolumes = [1, 2].map(index =>
      writeVolume(`report-part0${index}.zip`, `second-${index}`)
    )
    moveIssueReportVolumes(secondVolumes, secondFolder)
    expect(fs.readdirSync(secondFolder).sort()).toEqual(['report-part01.zip', 'report-part02.zip'])
    expect(fs.readdirSync(firstFolder).sort()).toEqual([
      'report-part01.zip',
      'report-part02.zip',
      'report-part03.zip',
    ])
    expect(fs.readFileSync(path.join(firstFolder, 'report-part03.zip'), 'utf-8')).toBe('first-3')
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

  it('移动失败时只清理本次生成的卷，保留其他文件夹内容', () => {
    const zipPath = path.join(root, 'report.zip')
    const earlierFolder = createIssueReportVolumeFolder(zipPath, NOW)
    fs.writeFileSync(path.join(earlierFolder, 'earlier.txt'), 'earlier', 'utf-8')

    const folder = createIssueReportVolumeFolder(zipPath, NOW)
    // 让第二卷的目标路径被目录占用，触发移动失败
    fs.mkdirSync(path.join(folder, 'report-part02.zip'))
    const volumes = [1, 2].map(index => writeVolume(`report-part0${index}.zip`, `run-${index}`))

    expect(() => moveIssueReportVolumes(volumes, folder)).toThrow()
    for (const volume of volumes) expect(fs.existsSync(volume)).toBe(false)
    expect(fs.readdirSync(folder)).toEqual(['report-part02.zip'])
    expect(fs.readFileSync(path.join(earlierFolder, 'earlier.txt'), 'utf-8')).toBe('earlier')
  })
})
