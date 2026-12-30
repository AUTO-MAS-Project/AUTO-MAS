import { mkdir, mkdtemp, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { afterEach, expect, it } from 'vite-plus/test'
import { installedSnapshot } from './releaseRegistry'

const roots: string[] = []

async function createTempRoot() {
  const root = await mkdtemp(join(tmpdir(), 'auto-mas-release-registry-'))
  roots.push(root)
  return root
}

async function writeDist(site: string, pkg: string, pluginId: string, version: string) {
  const info = join(site, `${pkg.replaceAll('-', '_')}-${version}.dist-info`)
  await mkdir(info, { recursive: true })
  await writeFile(
    join(info, 'METADATA'),
    [
      'Metadata-Version: 2.1',
      `Name: ${pkg}`,
      `Version: ${version}`,
      `Keywords: auto-mas-plugin,auto-mas-id:${pluginId}`,
      '',
    ].join('\n'),
    'utf8'
  )
}

afterEach(async () => {
  while (roots.length) {
    await rm(roots.pop()!, { recursive: true, force: true })
  }
})

it('干净旧目录及终态记录可正常只读迁移扫描', async () => {
  const root = await createTempRoot()
  const site = join(root, 'venv', process.platform === 'win32' ? 'Lib/site-packages' : 'lib/python3.12/site-packages')
  const legacyRoot = join(root, 'plugins/pypi')
  const legacySite = join(legacyRoot, 'site-packages')
  await mkdir(site, { recursive: true })
  await writeDist(legacySite, 'auto-mas-mumu-adapter', 'mumu_adapter', '0.2.0')

  for (const state of ['succeeded', 'failed'] as const) {
    await writeFile(
      join(legacyRoot, 'installation.json'),
      JSON.stringify({ progress: { state } }),
      'utf8'
    )
    const snapshot = await installedSnapshot(site, root, [])
    expect(snapshot.installed).toEqual([
      {
        packageName: 'auto-mas-mumu-adapter',
        pluginName: 'mumu_adapter',
        version: '0.2.0',
        requiresDist: [],
      },
    ])
  }
})

it.each([
  ['installation.json', '{"progress":{"state":"waiting_restart"}}'],
  ['installation.json', '{"progress":{"state":"applying"}}'],
  ['installation.json', '{"progress":{"state":"unknown"}}'],
  ['installation.json', '{"progress":null}'],
  ['installation.json', '{'],
  ['installation.tmp', 'partial'],
  ['site-packages.previous/original', 'old'],
  ['site-packages.failed/bad', 'bad'],
  ['site-packages.pending/new', 'new'],
  ['.publish-123/manifest.json', 'backup'],
])('旧目录存在未完成交接现场 %s 时阻断迁移扫描', async (relPath, content) => {
  const root = await createTempRoot()
  const site = join(root, 'venv', process.platform === 'win32' ? 'Lib/site-packages' : 'lib/python3.12/site-packages')
  const legacyRoot = join(root, 'plugins/pypi')
  const legacySite = join(legacyRoot, 'site-packages')
  await mkdir(site, { recursive: true })
  await writeDist(legacySite, 'auto-mas-mumu-adapter', 'mumu_adapter', '0.2.0')

  const artifact = join(legacyRoot, relPath)
  await mkdir(join(artifact, '..'), { recursive: true })
  await writeFile(artifact, content, 'utf8')

  await expect(installedSnapshot(site, root, [])).rejects.toThrow(/旧版插件安装/)
})

it.each(['failed', 'succeeded'] as const)(
  '终态记录 %s 不能掩盖残留的 site-packages.previous',
  async state => {
    const root = await createTempRoot()
    const site = join(root, 'venv', process.platform === 'win32' ? 'Lib/site-packages' : 'lib/python3.12/site-packages')
    const legacyRoot = join(root, 'plugins/pypi')
    await mkdir(join(legacyRoot, 'site-packages.previous'), { recursive: true })
    await mkdir(site, { recursive: true })
    await writeFile(
      join(legacyRoot, 'installation.json'),
      JSON.stringify({ progress: { state } }),
      'utf8'
    )

    await expect(installedSnapshot(site, root, [])).rejects.toThrow(/site-packages\.previous/)
  }
)

it('受管环境标记存在时只扫描当前 site-packages', async () => {
  const root = await createTempRoot()
  const venv = join(root, 'venv')
  const site = join(venv, process.platform === 'win32' ? 'Lib/site-packages' : 'lib/python3.12/site-packages')
  const legacyRoot = join(root, 'plugins/pypi')
  await mkdir(site, { recursive: true })
  await writeFile(join(venv, 'auto-mas-managed-plugins.marker'), '1\n', 'utf8')
  await writeDist(site, 'auto-mas-mumu-adapter', 'mumu_adapter', '0.3.0')
  await mkdir(join(legacyRoot, 'site-packages.previous'), { recursive: true })

  const snapshot = await installedSnapshot(site, root, [])
  expect(snapshot.installed.map(item => [item.pluginName, item.version])).toEqual([
    ['mumu_adapter', '0.3.0'],
  ])
})
