import * as fs from 'fs'
import { randomBytes } from 'node:crypto'
import { DatabaseSync } from 'node:sqlite'
import * as os from 'os'
import * as path from 'path'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vite-plus/test'
import AdmZip = require('adm-zip')
import { stringify } from 'yaml'
import { createInstallationIssueReport } from './installationIssueReportService'
import { resolveFrameworkIssueReport } from './maafwIssueReportService'
import { parseSpecialtyIssueReportRule } from './specialtyIssueReportRules'

import {
  addDebugDirectory,
  addDiagnosticFile,
  addDiagnosticText,
  CollectorState,
  maskVerbatimJsonText,
  writeIssueReportZip,
  writeReportArchive,
} from './issueReportCore'

vi.mock('fs', { spy: true })

vi.mock('./logger', () => ({
  getLogger: () => ({
    error: vi.fn(),
    warn: vi.fn(),
    info: vi.fn(),
    verbose: vi.fn(),
    debug: vi.fn(),
    silly: vi.fn(),
  }),
}))

let root: string

function write(relative: string, text: string): void {
  const target = path.join(root, relative)
  fs.mkdirSync(path.dirname(target), { recursive: true })
  fs.writeFileSync(target, text, 'utf-8')
}

function collect(archiveDir: string, ownDirectories: string[] = []) {
  const state: CollectorState = { zip: new AdmZip(), entries: [], archiveBytes: 0 }
  addDebugDirectory(state, path.join(root, 'debug'), archiveDir, ownDirectories)
  return state.zip.getEntries()
}

function pathsOf(entries: ReturnType<typeof collect>): string[] {
  return entries.map(entry => entry.entryName)
}

function installationRule(
  plugin: string,
  configType: string,
  archivePrefix: string,
  options: Record<string, unknown>
) {
  const rule = parseSpecialtyIssueReportRule(
    { configType, archivePrefix, displayName: archivePrefix, ...options },
    plugin,
    configType
  )
  if (rule.kind !== 'installation') throw new Error('需要安装目录规则')
  return rule
}

function frameworkTarget(scriptId: string) {
  return resolveFrameworkIssueReport(
    root,
    scriptId,
    { configType: 'MaaFWConfig', displayName: 'MFW', scope: 'project' },
    new Set(['MaaFWConfig', 'M9AConfig', 'MSSConfig'])
  )
}

describe('专项问题包保存位置', () => {
  it('已存在的保存目录无需 mkdir，且能写出有效 ZIP', async () => {
    const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'export-issue-report-'))
    try {
      const output = path.join(directory, 'report.zip')
      const zip = new AdmZip()
      zip.addFile('fixture.txt', Buffer.from('fixture'))

      vi.mocked(fs.mkdirSync).mockClear()
      await writeIssueReportZip(zip, output)

      expect(fs.mkdirSync).not.toHaveBeenCalled()
      expect(new AdmZip(output).readAsText('fixture.txt')).toBe('fixture')
    } finally {
      fs.rmSync(directory, { recursive: true, force: true })
    }
  })
})

describe('MAA 静态问题包规则', () => {
  beforeEach(() => {
    root = fs.mkdtempSync(path.join(os.tmpdir(), 'maa-issue-report-'))
  })

  afterEach(() => {
    fs.rmSync(root, { recursive: true, force: true })
  })

  it('保留两个安装各自的日志和截图，并从专项诊断中只收最新一张图', async () => {
    const a = 'a-installation'
    const b = 'b-installation'
    write(
      'config/scripts.yaml',
      stringify({
        order: ['a', 'b', 'shared'].map(uid => ({ uid, type: 'MaaConfig' })),
        data: {
          a: { Info: { Path: path.join(root, a) } },
          b: { Info: { Path: path.join(root, b) } },
          shared: { Info: { Path: path.join(root, b) } },
        },
      })
    )
    for (const installation of [a, b]) {
      write(`${installation}/debug/gui.log`, `password=${installation}-private\n`)
      write(`${installation}/debug/interface/current.png`, 'latest')
      write(`${installation}/debug/interface/old.png`, 'old')
      fs.utimesSync(path.join(root, installation, 'debug/interface/old.png'), 100, 100)
    }
    const logAlias = path.join(root, a, 'debug/gui.log')
    const rotated = path.join(root, a, 'debug/gui.log.1')
    fs.renameSync(logAlias, rotated)
    try {
      fs.symlinkSync(path.basename(rotated), logAlias, 'file')
    } catch (error) {
      if (process.platform !== 'win32' || (error as NodeJS.ErrnoException).code !== 'EPERM')
        throw error
      fs.renameSync(rotated, logAlias)
    }
    write('debug/maa-failure/old.png', 'old')
    fs.utimesSync(path.join(root, 'debug/maa-failure/old.png'), 100, 100)
    write('debug/maa-failure/new.png', 'latest')
    write('debug/oknte-launcher-start/other.log', 'other')

    const options = {
      installationPathField: 'Path',
      installationFiles: [
        'debug/gui.log',
        'debug/asst.log',
        'debug/gui.bak.log',
        'debug/asst.bak.log',
      ],
      installationImageDirectories: ['debug/interface'],
      diagnosticImageDirectory: 'maa-failure',
      preserveInstallationPaths: true,
      requireInstallation: true,
      logOnly: true,
      hostHistory: 'recent-failures',
    }
    const rule = installationRule('maa_adapter', 'MaaConfig', 'maa', options)
    const output = path.join(root, 'report.zip')
    expect(await createInstallationIssueReport(root, output, rule)).toMatchObject({
      success: true,
      collectedCount: 5,
      incompleteCount: 0,
      zipPath: output,
    })
    expect(
      new AdmZip(output).getEntries().map(entry => [entry.entryName, entry.getData().toString()])
    ).toEqual([
      ['logs/auto-mas/maa-failure/new.png', 'latest'],
      ['maa/maa-1/debug/gui.log', 'password=***\n'],
      ['maa/maa-1/debug/interface/current.png', 'latest'],
      ['maa/maa-2/debug/gui.log', 'password=***\n'],
      ['maa/maa-2/debug/interface/current.png', 'latest'],
    ])
    expect(() =>
      installationRule('maa_adapter', 'MaaConfig', 'maa', {
        ...options,
        installationFiles: ['../outside.log'],
      })
    ).toThrow('路径无效')
  })
})

describe('BetterGI 安装日志规则', () => {
  beforeEach(() => {
    root = fs.mkdtempSync(path.join(os.tmpdir(), 'bettergi-issue-report-'))
  })

  afterEach(() => {
    fs.rmSync(root, { recursive: true, force: true })
  })

  it('读取新的文件名前缀，仍为每个安装独立选择最新日志', async () => {
    const installations = ['a', 'b']
    write(
      'config/scripts.yaml',
      stringify({
        order: installations.map(uid => ({ uid, type: 'BetterGIConfig' })),
        data: Object.fromEntries(
          installations.map(uid => [uid, { Info: { RootPath: path.join(root, uid) } }])
        ),
      })
    )
    for (const installation of installations) {
      write(`${installation}/log/better-genshin-impact20261130.log`, 'old upstream name')
      write(`${installation}/log/capture-20261129.log`, 'previous')
      fs.utimesSync(path.join(root, installation, 'log/capture-20261129.log'), 100, 100)
      write(`${installation}/log/capture-20261130.log`, installation)
    }
    const rule = installationRule('bettergi_adapter', 'BetterGIConfig', 'bettergi', {
      installationPathField: 'RootPath',
      recentInstallationFiles: [
        {
          directory: 'log',
          archiveDirectory: 'log',
          prefix: 'capture-',
          extension: '.log',
          order: 'modified',
          limit: 1,
        },
      ],
    })
    const output = path.join(root, 'report.zip')
    expect((await createInstallationIssueReport(root, output, rule)).success).toBe(true)
    expect(
      new AdmZip(output).getEntries().map(entry => [entry.entryName, entry.getData().toString()])
    ).toEqual([
      ['bettergi/bettergi-1/log/capture-20261130.log', 'a'],
      ['bettergi/bettergi-2/log/capture-20261130.log', 'b'],
    ])
  })
})

describe('MaaFW 托管卡片的问题包', () => {
  beforeEach(() => {
    root = fs.mkdtempSync(path.join(os.tmpdir(), 'maafw-issue-report-'))
  })

  afterEach(() => {
    fs.rmSync(root, { recursive: true, force: true })
  })

  it('同一项目共用问题包，排除同名或同路径重新导入的旧日志', async () => {
    const entries = [
      { uid: '00000000000100000000000000000000', project: 'MaaYuan', name: '官服' },
      { uid: '00000000000200000000000000000000', project: 'MaaYuan', name: '台服' },
      { uid: '00000000000300000000000000000000', project: 'OtherMaaFW', name: '其他项目' },
    ]
    write(
      'config/scripts.yaml',
      stringify({
        order: entries.map(({ uid }) => ({ uid, type: 'MaaFWConfig' })),
        data: Object.fromEntries(
          entries.map(({ uid, name }) => [
            uid,
            {
              Info: { Name: name, Path: path.join(root, 'source', name) },
              UserData: {
                order: [{ uid: 'account' }],
                data: { account: { Info: { Name: '同名账号' } } },
              },
            },
          ])
        ),
      })
    )
    for (const { uid, project } of entries)
      write(`data/mfw/${uid.slice(0, 12)}/interface.json`, JSON.stringify({ name: project }))
    write('history/deleted.log', 'MaaFW 运行总览: project=MaaYuan; deleted')
    write('history/reimported.log', 'old log from the previous import')
    write(
      'history/reimported.worker.log',
      `使用来源 ${path.join(root, 'source', '官服', 'resources')}`
    )
    write('history/current.log', 'current managed script log')
    write('history/current.worker.log', '使用视图 C:/test/mfw/000000000001/resource')
    const database = new DatabaseSync(path.join(root, 'data/history.db'))
    try {
      database.exec(`
        CREATE TABLE records (
          id TEXT, time TEXT, timestamp REAL, date TEXT, username TEXT, script_name TEXT,
          status TEXT, message TEXT, data TEXT, log_path TEXT, storage_errors TEXT
        );
        CREATE TABLE attachments (
          id TEXT, record_id TEXT, kind TEXT, role TEXT, display_name TEXT, relative_path TEXT,
          byte_size INTEGER, available INTEGER, unavailable_reason TEXT
        );
        INSERT INTO records VALUES (
          'old-run', '01:30', 100, '2026-11-29', '同名账号', '官服',
          'error', '旧运行', '{}', 'deleted.log', '[]'
        );
        INSERT INTO records VALUES (
          'current-run', '02:30', 200, '2026-11-29', '同名账号', '官服',
          'error', '当前运行', '{}', 'current.log', '[]'
        );
        INSERT INTO records VALUES (
          'reimported-run', '01:40', 125, '2026-11-29', '前一账号', '前一托管',
          'error', '同目录重新导入前的运行', '{}', 'reimported.log', '[]'
        );
        INSERT INTO attachments VALUES (
          'worker', 'current-run', 'file', 'worker_log', 'worker', 'current.worker.log', 60, 1, NULL
        );
        INSERT INTO attachments VALUES (
          'worker-old', 'reimported-run', 'file', 'worker_log', 'worker', 'reimported.worker.log', 60, 1, NULL
        );
      `)
    } finally {
      database.close()
    }
    const target = frameworkTarget(entries[0].uid)!
    expect(target.fileNamePrefix).toBe('MFW-MaaYuan-logs')
    expect(frameworkTarget(entries[1].uid)?.fileNamePrefix).toBe(target.fileNamePrefix)
    const output = path.join(root, 'report.zip')
    expect((await target.save(output)).success).toBe(true)
    expect(pathsOf(new AdmZip(output).getEntries())).toEqual([
      'manifest.json',
      'scripts/000000000001/history/2026-11-29/current-run/current.log',
      'scripts/000000000001/history/2026-11-29/current-run/current.worker.log',
      'scripts/000000000001/history/2026-11-29/current-run/record.json',
      'scripts/000000000001/project/interface.json',
      'scripts/000000000001/script-config.json',
      'scripts/000000000002/project/interface.json',
      'scripts/000000000002/script-config.json',
    ])
  })

  it('根据导入来源恢复项目名，无法确认项目时隔离各托管', async () => {
    const snapshots = [
      ['00000000000100000000000000000000', 'copied-view'],
      ['00000000000200000000000000000000', 'source-only'],
      ['00000000000300000000000000000000', 'missing-a'],
      ['00000000000400000000000000000000', 'missing-b'],
    ] as const
    write(
      'config/scripts.yaml',
      stringify({
        order: snapshots.map(([uid]) => ({ uid, type: 'MaaFWConfig' })),
        data: Object.fromEntries(
          snapshots.map(([uid, name]) => [
            uid,
            { Info: { Name: name, Path: path.join(root, name) } },
          ])
        ),
      })
    )
    write('data/mfw/000000000001/interface.json', '{"name":"MaaYuan"}')
    write('source-only/interface.json', '{"name":"MaaYuan"}')

    const targets = snapshots.map(([uid]) => frameworkTarget(uid)!)
    const groups = []
    for (const [index, target] of targets.entries()) {
      const destination = path.join(root, `report-${index}.zip`)
      expect((await target.save(destination)).success).toBe(true)
      const manifest = JSON.parse(new AdmZip(destination).readAsText('manifest.json'))
      groups.push(manifest.scripts.map((script: { uid: string }) => script.uid))
    }
    expect(groups).toEqual([
      [snapshots[0][0], snapshots[1][0]],
      [snapshots[0][0], snapshots[1][0]],
      [snapshots[2][0]],
      [snapshots[3][0]],
    ])
  })
})

describe('addDebugDirectory 只收声明方自己的诊断子目录', () => {
  beforeEach(() => {
    root = fs.mkdtempSync(path.join(os.tmpdir(), 'issue-report-core-'))
  })

  afterEach(() => {
    fs.rmSync(root, { recursive: true, force: true })
  })

  it('收顶层文件与 ownAdapter 声明的目录，其他专项与未登记目录都跳过', () => {
    write('debug/app.log', 'app log')
    write('debug/oknte-launcher-start/launcher-error.jpg', 'oknte')
    write('debug/maaend-login/login-error.jpg', 'maaend')
    write('debug/okww-account-switch/switch-error.jpg', 'okww')
    write('debug/new-adapter-diag/detail.log', '未登记的新目录')

    const entries = collect('logs/auto-mas', ['oknte-launcher-start'])

    expect(pathsOf(entries)).toContain('logs/auto-mas/app.log')
    expect(pathsOf(entries)).toContain('logs/auto-mas/oknte-launcher-start/launcher-error.jpg')
    expect(pathsOf(entries)).not.toContain('logs/auto-mas/maaend-login/login-error.jpg')
    expect(pathsOf(entries)).not.toContain('logs/auto-mas/okww-account-switch/switch-error.jpg')
    expect(pathsOf(entries)).not.toContain('logs/auto-mas/new-adapter-diag/detail.log')
  })
})

describe('addDiagnosticFile 收解析不了的 .json', () => {
  beforeEach(() => {
    root = fs.mkdtempSync(path.join(os.tmpdir(), 'issue-report-core-'))
  })
  afterEach(() => {
    fs.rmSync(root, { recursive: true, force: true })
  })

  const collectText = (relative: string) => {
    const state: CollectorState = { zip: new AdmZip(), entries: [], archiveBytes: 0 }
    addDiagnosticFile(state, path.join(root, relative), 'out/file.json')
    return state.zip.getEntry('out/file.json')!.getData().toString('utf-8')
  }

  it('带注释的 .json 里转义写法与普通写法的推送地址都打码，按键名的打码照旧', () => {
    // 普通字符串写转义：'\\/' 与 '\\u002F' 是原文里的反斜杠转义
    const text = [
      '{',
      '  // 注释 https://api.day.app/SECRET_K',
      '  "a": "https:\\/\\/api.day.app\\/SECRET_L",',
      '  "b": "https:\\u002F\\u002Fapi.day.app\\u002fSECRET_M",',
      '  "c": "https://api.day.app/SECRET_N",',
      '  "password": "SECRET_O"',
      '}',
    ].join('\n')
    expect(text).toContain('\\u002F')
    write('debug/conf.json', text)

    const stored = collectText('debug/conf.json')

    expect(stored).not.toMatch(/SECRET_[KLMNO]/)
    expect(stored).toContain('// 注释 https://api.day.app/***')
    expect(stored).toContain('"a": "https://api.day.app/***"')
  })
})

describe('maskVerbatimJsonText 原文打码', () => {
  it('主目录的原样、JSON 转义、正斜杠三种写法都换成 <HOME>', () => {
    // 这里的输入一律用普通字符串写转义（'\\u002F' 是原文里的六个字符），不用 String.raw：
    // 转译后 String.raw 里的 \u 转义会被解码，测不到原文里的转义写法
    const HOME = 'C:\\Users\\tester'
    const mask = (text: string) => maskVerbatimJsonText(text, HOME)
    const text = [
      '{ "a": "C:\\\\Users\\\\tester\\\\proj", "b": "C:/Users/tester/proj" }',
      '// 原样 C:\\Users\\tester\\raw',
    ].join('\n')
    expect(text).toContain('C:\\\\Users\\\\tester')
    const masked = mask(text)
    expect(masked).not.toContain('tester')
    expect(masked.match(/<HOME>/g)).toHaveLength(3)
    const malformed =
      '{ "a": "bad \\x https://api.day.app/SECRET_G", "b": "未闭合 https://api.day.app/SECRET_H\n}'
    let malformedMasked = ''
    expect(() => {
      malformedMasked = mask(malformed)
    }).not.toThrow()
    expect(malformedMasked).not.toMatch(/SECRET_[GH]/)
    expect(mask('"')).toBe('"')
    expect(mask('"\\')).toBe('"\\')
  })
})

describe('OK-WW 启动器日志问题包', () => {
  beforeEach(() => {
    root = fs.mkdtempSync(path.join(os.tmpdir(), 'okww-report-'))
  })

  afterEach(() => {
    fs.rmSync(root, { recursive: true, force: true })
  })

  it('过大的启动器日志保留脱敏后的末尾', async () => {
    const installation = path.join(root, 'installation')
    write(
      'config/scripts.yaml',
      JSON.stringify({
        order: [{ uid: '1', type: 'OkwwConfig' }],
        data: { '1': { info: { root_path: installation }, Info: { RootPath: 'ignored' } } },
      })
    )
    write('installation/logs/app.2026-11-05', `Python: ${os.homedir()}${path.sep}python.exe\n`)
    write(
      'installation/logs/app.2026-11-06',
      `${'old line\n'.repeat(3_000_000)}${os.homedir()}${path.sep}tail\n`
    )
    const rule = installationRule('okww_adapter', 'OkwwConfig', 'okww', {
      installationPathField: 'RootPath',
      recentInstallationFiles: [
        {
          directory: 'logs',
          archiveDirectory: 'launcher',
          prefix: 'app.',
          dateSuffix: 'yyyy-mm-dd',
          order: 'name',
          limit: 2,
        },
      ],
    })
    const output = path.join(root, 'report.zip')
    expect((await createInstallationIssueReport(root, output, rule)).success).toBe(true)
    const zip = new AdmZip(output)
    const dated = zip.getEntry('okww/okww-1/launcher/app.2026-11-05')!.getData().toString('utf-8')
    expect(dated).not.toContain(os.homedir())
    expect(dated).toContain(`<HOME>${path.sep}python.exe`)
    const content = zip
      .getEntry('okww/okww-1/launcher/app.2026-11-06.tail')!
      .getData()
      .toString('utf-8')
    expect(content).toContain('<HOME>')
    expect(content).not.toContain(os.homedir())
    expect(content).toContain('tail')
  })
})

describe('Whimbox 滚动压缩日志问题包', () => {
  beforeEach(() => {
    root = fs.mkdtempSync(path.join(os.tmpdir(), 'whimbox-report-'))
  })

  afterEach(() => {
    fs.rmSync(root, { recursive: true, force: true })
  })

  it('保留日志分卷格式并脱敏里面的无扩展名日志', async () => {
    const installation = path.join(root, 'installation')
    write(
      'config/scripts.yaml',
      stringify({
        order: [{ uid: '1', type: 'WhimboxConfig' }],
        data: { '1': { Info: { RootPath: installation } } },
      })
    )
    const source = new AdmZip()
    source.addFile('whimbox-2026-11-06', Buffer.from('password=fixture-private\n'))
    source.writeZip(path.join(installation, 'logs', 'whimbox-2026-11-06.log.zip'))

    const output = path.join(root, 'report.zip')
    const rule = installationRule('whimbox_adapter', 'WhimboxConfig', 'whimbox', {
      installationPathField: 'RootPath',
      recentInstallationFiles: [
        {
          directory: 'logs',
          archiveDirectory: '',
          prefix: 'whimbox-',
          order: 'modified',
          limit: 1,
        },
      ],
    })
    expect((await createInstallationIssueReport(root, output, rule)).success).toBe(true)
    const report = new AdmZip(output)
    const archived = report.getEntry('whimbox/whimbox-1/whimbox-2026-11-06.log.zip')
    expect(archived).not.toBeNull()
    expect(new AdmZip(archived!.getData()).readAsText('whimbox-2026-11-06')).toBe('password=***\n')
  })
})

describe('Whimbox 配置快照', () => {
  beforeEach(() => {
    root = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), 'whimbox-snapshots-')))
  })

  afterEach(() => {
    vi.mocked(fs.readdirSync).mockRestore()
    fs.rmSync(root, { recursive: true, force: true })
  })

  it('一个不可读的指纹目录后还有快照时，仍收录最新可读的一份', async () => {
    const directory = 'data/WhimboxBackups/native'
    const snapshotRoot = path.join(root, directory)
    const blocked = path.join(snapshotRoot, '00-blocked')
    write(`${directory}/00-blocked/20260110/config.json`, '{"label":"blocked"}')
    write(`${directory}/01-readable/20260111/config.json`, '{"label":"newest","token":"secret"}')

    const nativeFs = await vi.importActual<typeof fs>('fs')
    vi.mocked(fs.readdirSync).mockImplementation((...args) => {
      if (args[0] === blocked) throw new Error('fixture bucket unreadable')
      const entries = Reflect.apply(nativeFs.readdirSync, nativeFs, args)
      if (args[0] === snapshotRoot) {
        return (entries as fs.Dirent[]).sort((first, second) =>
          first.name.localeCompare(second.name)
        )
      }
      return entries
    })

    const rule = installationRule('whimbox_adapter', 'WhimboxConfig', 'whimbox', {
      installationPathField: 'RootPath',
      latestConfigurationSnapshot: {
        directory,
        file: 'config.json',
        archivePath: 'config-snapshot/config.json',
      },
    })
    const output = path.join(root, 'report.zip')
    expect(await createInstallationIssueReport(root, output, rule)).toMatchObject({
      success: true,
      incompleteCount: 1,
    })
    const contents = new AdmZip(output).readAsText('whimbox/config-snapshot/config.json')
    expect(JSON.parse(contents)).toEqual({ label: 'newest', token: '***' })
  })
})

describe('ZZZ-OD 插件配置的问题包', () => {
  beforeEach(() => {
    root = fs.mkdtempSync(path.join(os.tmpdir(), 'zzzod-report-'))
  })

  afterEach(() => {
    fs.rmSync(root, { recursive: true, force: true })
  })

  it('从插件托管索引定位安装，保留原生日志和脱敏注册表', async () => {
    const installation = path.join(root, 'installation')
    write(
      'config/scripts.yaml',
      stringify({
        order: [{ uid: '1', type: 'ZzzOdConfig' }],
        data: {
          '1': { info: {}, Info: { RootPath: installation }, users: { order: [], data: {} } },
        },
      })
    )
    write('installation/.log/log.txt', '一条龙已启动 https://api.day.app/LOG_SECRET\n')
    write(
      'installation/config/one_dragon.yml',
      'instance_list: []\nwebhook: https://api.day.app/CONFIG_SECRET\n'
    )
    write('installation/config/01/game_account.yml', 'password: ACCOUNT_SECRET\n')

    const output = path.join(root, 'report.zip')
    const rule = installationRule('zzzod_adapter', 'ZzzOdConfig', 'zzzod', {
      installationPathField: 'RootPath',
      installationFiles: ['.log/log.txt'],
      installationConfigurationFiles: ['config/one_dragon.yml'],
    })
    expect((await createInstallationIssueReport(root, output, rule)).success).toBe(true)
    const zip = new AdmZip(output)
    const log = zip.getEntry('zzzod/zzzod-1/log.txt')!.getData().toString('utf-8')
    const registry = zip
      .getEntry('zzzod/zzzod-1/config/one_dragon.yml')!
      .getData()
      .toString('utf-8')
    expect(log).toContain('一条龙已启动')
    expect(log).not.toContain('LOG_SECRET')
    expect(registry).toContain('instance_list')
    expect(registry).not.toContain('CONFIG_SECRET')
    expect(pathsOf(zip.getEntries())).not.toContain('zzzod/zzzod-1/config/01/game_account.yml')
  })
})

describe('问题包自动分卷与多截图目录', () => {
  beforeEach(() => {
    root = fs.mkdtempSync(path.join(os.tmpdir(), 'issue-report-split-'))
  })

  afterEach(() => {
    vi.mocked(fs.renameSync).mockRestore()
    fs.rmSync(root, { recursive: true, force: true })
  })

  it('安装截图目录按各自张数收集并按修改时间优先保留较新的文件', async () => {
    write(
      'config/scripts.yaml',
      stringify({
        order: [{ uid: '1', type: 'MaaConfig' }],
        data: { '1': { Info: { Path: path.join(root, 'installation') } } },
      })
    )
    write('installation/debug/interface/old.png', 'old')
    write('installation/debug/interface/middle.png', 'middle')
    write('installation/debug/interface/new.png', 'new')
    write('installation/debug/on_error/error-old.png', 'error-old')
    write('installation/debug/on_error/error-new.png', 'error-new')
    fs.utimesSync(path.join(root, 'installation/debug/interface/old.png'), 100, 100)
    fs.utimesSync(path.join(root, 'installation/debug/interface/middle.png'), 200, 200)
    fs.utimesSync(path.join(root, 'installation/debug/interface/new.png'), 300, 300)
    fs.utimesSync(path.join(root, 'installation/debug/on_error/error-old.png'), 100, 100)
    fs.utimesSync(path.join(root, 'installation/debug/on_error/error-new.png'), 200, 200)

    const output = path.join(root, 'report.zip')
    const rule = installationRule('maa_adapter', 'MaaConfig', 'maa', {
      installationPathField: 'Path',
      installationImageDirectories: [
        { directory: 'debug/interface', limit: 2 },
        { directory: 'debug/on_error', limit: 1 },
      ],
    })
    expect((await createInstallationIssueReport(root, output, rule)).success).toBe(true)

    const names = pathsOf(new AdmZip(output).getEntries())
    expect(names).toContain('maa/maa-1/debug/interface/new.png')
    expect(names).toContain('maa/maa-1/debug/interface/middle.png')
    expect(names).toContain('maa/maa-1/debug/on_error/error-new.png')
    expect(names).not.toContain('maa/maa-1/debug/interface/old.png')
    expect(names).not.toContain('maa/maa-1/debug/on_error/error-old.png')
  })

  it('校验截图目录与分卷规则，字符串目录默认为一张', () => {
    expect(() =>
      installationRule('maa_adapter', 'MaaConfig', 'maa', {
        installationPathField: 'Path',
        installationImageDirectories: [{ directory: 'debug/interface', limit: 0 }],
      })
    ).toThrow('截图目录规则无效')
    expect(() =>
      installationRule('maa_adapter', 'MaaConfig', 'maa', {
        installationPathField: 'Path',
        installationImageDirectories: [{ directory: 'debug/interface', limit: 21 }],
      })
    ).toThrow('截图目录规则无效')
    expect(() =>
      installationRule('maa_adapter', 'MaaConfig', 'maa', {
        installationPathField: 'Path',
        splitVolumes: 'yes',
      })
    ).toThrow('收集选项无效')
    const rule = installationRule('maa_adapter', 'MaaConfig', 'maa', {
      installationPathField: 'Path',
      installationImageDirectories: ['debug/interface'],
      splitVolumes: true,
    })
    expect(rule.installationImageDirectories).toEqual([{ directory: 'debug/interface', limit: 1 }])
    expect(rule.splitVolumes).toBe(true)
  })

  it('开启分卷但未超限时写单个 ZIP 并由 manifest 记录卷清单', async () => {
    write(
      'config/scripts.yaml',
      stringify({
        order: [{ uid: '1', type: 'MaaConfig' }],
        data: { '1': { Info: { Path: path.join(root, 'installation') } } },
      })
    )
    write('installation/debug/gui.log', 'password=split-private\n')
    const output = path.join(root, 'report.zip')
    const rule = installationRule('maa_adapter', 'MaaConfig', 'maa', {
      installationPathField: 'Path',
      installationFiles: ['debug/gui.log'],
      splitVolumes: true,
    })
    await expect(createInstallationIssueReport(root, output, rule)).resolves.toMatchObject({
      success: true,
      zipPath: output,
      volumes: [output],
    })

    const zip = new AdmZip(output)
    expect(JSON.parse(zip.readAsText('manifest.json'))).toMatchObject({
      report: 'installation',
      configType: 'MaaConfig',
      volumeCount: 1,
      volumes: [{ file: path.basename(output), entries: ['maa/maa-1/gui.log'] }],
    })
    const log = zip.readAsText('maa/maa-1/gui.log')
    expect(log).toContain('password=***')
    expect(log).not.toContain('split-private')
  })

  it('按收集顺序分卷时文字与脱敏配置优先落入第一卷', async () => {
    const state: CollectorState = {
      zip: new AdmZip(),
      entries: [],
      archiveBytes: 0,
      maxVolumeBytes: 2000,
    }
    addDiagnosticText(state, 'password=split-secret\n', 'logs/auto-mas/core.log')
    const imagePath = path.join(root, 'big.png')
    fs.writeFileSync(imagePath, randomBytes(1500))
    addDiagnosticFile(state, imagePath, 'maa/maa-1/debug/interface/big.png')

    const output = path.join(root, 'report.zip')
    const volumes = await writeReportArchive(state, output, {
      splitVolumes: true,
      manifest: { report: 'installation', configType: 'MaaConfig' },
    })
    expect(volumes).toEqual([
      path.join(root, 'report-part01.zip'),
      path.join(root, 'report-part02.zip'),
    ])
    expect(fs.existsSync(output)).toBe(false)

    const first = new AdmZip(volumes[0])
    const second = new AdmZip(volumes[1])
    expect(JSON.parse(first.readAsText('manifest.json'))).toMatchObject({
      report: 'installation',
      configType: 'MaaConfig',
      volumeCount: 2,
      volumes: [
        { file: 'report-part01.zip', entries: ['logs/auto-mas/core.log'] },
        { file: 'report-part02.zip', entries: ['maa/maa-1/debug/interface/big.png'] },
      ],
    })
    const log = first.readAsText('logs/auto-mas/core.log')
    expect(log).toBe('password=***\n')
    expect(second.getEntry('maa/maa-1/debug/interface/big.png')).not.toBeNull()
    for (const volume of volumes) expect(fs.statSync(volume).size).toBeLessThanOrEqual(2000)
    expect(fs.readdirSync(root).filter(name => name.endsWith('.tmp'))).toEqual([])
  })

  it('分卷写入失败时清理 .tmp 与已写出的残片', async () => {
    const state: CollectorState = {
      zip: new AdmZip(),
      entries: [],
      archiveBytes: 0,
      maxVolumeBytes: 2000,
    }
    for (const index of [1, 2, 3]) {
      const imagePath = path.join(root, `big-${index}.png`)
      fs.writeFileSync(imagePath, randomBytes(900))
      addDiagnosticFile(state, imagePath, `maa/maa-1/debug/interface/big-${index}.png`)
    }
    const nativeRename = fs.renameSync
    let renames = 0
    vi.mocked(fs.renameSync).mockImplementation((...args) => {
      renames += 1
      if (renames === 2) throw new Error('rename failed')
      return Reflect.apply(nativeRename, fs, args)
    })
    const output = path.join(root, 'report.zip')
    await expect(writeReportArchive(state, output, { splitVolumes: true })).rejects.toThrow(
      'rename failed'
    )
    expect(fs.readdirSync(root).filter(name => name.startsWith('report'))).toEqual([])
  })

  it('单条超限大文件被记录并跳过，其余小文件照常导出', async () => {
    const state: CollectorState = {
      zip: new AdmZip(),
      entries: [],
      archiveBytes: 0,
      maxVolumeBytes: 2000,
    }
    addDiagnosticText(state, 'password=keep-secret\n', 'logs/auto-mas/core.log')
    const dumpPath = path.join(root, 'huge.dmp')
    fs.writeFileSync(dumpPath, randomBytes(4000))
    addDiagnosticFile(state, dumpPath, 'maa/maa-1/dumps/crash.dmp')

    const output = path.join(root, 'report.zip')
    await expect(
      writeReportArchive(state, output, {
        splitVolumes: true,
        manifest: { report: 'installation', configType: 'MaaConfig' },
      })
    ).resolves.toEqual([output])

    const zip = new AdmZip(output)
    const names = pathsOf(zip.getEntries())
    expect(names).toContain('logs/auto-mas/core.log')
    expect(names).not.toContain('maa/maa-1/dumps/crash.dmp')
    expect(zip.readAsText('logs/auto-mas/core.log')).toBe('password=***\n')
    const manifest = JSON.parse(zip.readAsText('manifest.json'))
    expect(manifest.volumeCount).toBe(1)
    expect(manifest.volumes[0].entries).toEqual(['logs/auto-mas/core.log'])
    expect(manifest.entries).toContainEqual(
      expect.objectContaining({
        path: 'maa/maa-1/dumps/crash.dmp',
        status: 'skipped',
        reason: '文件超过单卷大小上限，已跳过',
      })
    )
  })

  it('滚动日志规则只允许保留一份崩溃转储', () => {
    const recentInstallationFiles = (limit: number) => [
      {
        directory: 'debug/dumps',
        archiveDirectory: 'dumps',
        prefix: 'crash-',
        extension: '.dmp',
        order: 'modified',
        limit,
      },
    ]
    expect(() =>
      installationRule('maa_adapter', 'MaaConfig', 'maa', {
        installationPathField: 'Path',
        recentInstallationFiles: recentInstallationFiles(2),
      })
    ).toThrow('滚动日志规则无效')
    expect(
      installationRule('maa_adapter', 'MaaConfig', 'maa', {
        installationPathField: 'Path',
        recentInstallationFiles: recentInstallationFiles(1),
      }).recentInstallationFiles[0].limit
    ).toBe(1)
  })

  it('首条成员单独能装下、加清单才超限时移到后续分卷而不是被跳过', async () => {
    const content = randomBytes(1200).toString('hex')
    const probe = new AdmZip()
    probe.addFile('logs/auto-mas/core.log', Buffer.from(content, 'utf-8'))
    const soloSize = probe.toBuffer().byteLength
    const state: CollectorState = {
      zip: new AdmZip(),
      entries: [],
      archiveBytes: 0,
      maxVolumeBytes: soloSize + 20,
    }
    addDiagnosticText(state, content, 'logs/auto-mas/core.log')
    const output = path.join(root, 'report.zip')
    const volumes = await writeReportArchive(state, output, {
      splitVolumes: true,
      manifest: { report: 'installation', configType: 'MaaConfig' },
    })
    expect(volumes).toEqual([
      path.join(root, 'report-part01.zip'),
      path.join(root, 'report-part02.zip'),
    ])
    const first = new AdmZip(volumes[0])
    const second = new AdmZip(volumes[1])
    const manifest = JSON.parse(first.readAsText('manifest.json'))
    expect(manifest.volumeCount).toBe(2)
    expect(manifest.volumes[0].entries).toEqual([])
    expect(manifest.volumes[1].entries).toEqual(['logs/auto-mas/core.log'])
    expect(second.getEntry('logs/auto-mas/core.log')).not.toBeNull()
    expect(manifest.entries).toContainEqual(
      expect.objectContaining({ path: 'logs/auto-mas/core.log', status: 'included' })
    )
    for (const volume of volumes)
      expect(fs.statSync(volume).size).toBeLessThanOrEqual(soloSize + 20)
  })

  it('全部条目都超过单卷上限时写只含清单的单卷并逐条记录跳过', async () => {
    const state: CollectorState = {
      zip: new AdmZip(),
      entries: [],
      archiveBytes: 0,
      maxVolumeBytes: 2000,
    }
    for (const index of [1, 2]) {
      const dumpPath = path.join(root, `huge-${index}.dmp`)
      fs.writeFileSync(dumpPath, randomBytes(3000))
      addDiagnosticFile(state, dumpPath, `maa/maa-1/dumps/crash-${index}.dmp`)
    }
    const output = path.join(root, 'report.zip')
    await expect(
      writeReportArchive(state, output, {
        splitVolumes: true,
        manifest: { report: 'installation', configType: 'MaaConfig' },
      })
    ).resolves.toEqual([output])
    const zip = new AdmZip(output)
    expect(pathsOf(zip.getEntries())).toEqual(['manifest.json'])
    const manifest = JSON.parse(zip.readAsText('manifest.json'))
    expect(manifest.volumeCount).toBe(1)
    for (const index of [1, 2]) {
      expect(manifest.entries).toContainEqual(
        expect.objectContaining({
          path: `maa/maa-1/dumps/crash-${index}.dmp`,
          status: 'skipped',
          reason: '文件超过单卷大小上限，已跳过',
        })
      )
    }
  })

  it('滚动日志规则中的 .dmp 按原字节收集，不被当作文本改写或截尾', async () => {
    write(
      'config/scripts.yaml',
      stringify({
        order: [{ uid: '1', type: 'MaaConfig' }],
        data: { '1': { Info: { Path: path.join(root, 'installation') } } },
      })
    )
    const dump = randomBytes(2048)
    const dumpPath = path.join(root, 'installation/debug/dumps/crash-2026-12-25.dmp')
    fs.mkdirSync(path.dirname(dumpPath), { recursive: true })
    fs.writeFileSync(dumpPath, dump)
    const output = path.join(root, 'report.zip')
    const rule = installationRule('maa_adapter', 'MaaConfig', 'maa', {
      installationPathField: 'Path',
      recentInstallationFiles: [
        {
          directory: 'debug/dumps',
          archiveDirectory: 'dumps',
          prefix: 'crash-',
          extension: '.dmp',
          order: 'modified',
          limit: 1,
        },
      ],
    })
    expect((await createInstallationIssueReport(root, output, rule)).success).toBe(true)
    const zip = new AdmZip(output)
    const archivePath = 'maa/maa-1/dumps/crash-2026-12-25.dmp'
    expect(zip.getEntry(archivePath)).not.toBeNull()
    expect(zip.readFile(archivePath)?.equals(dump)).toBe(true)
  })
})
