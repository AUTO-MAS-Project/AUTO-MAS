import assert from 'node:assert/strict'
import { mkdtemp, readFile, readdir, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { test } from 'node:test'
import { parse as parseToml } from 'smol-toml'
import { parse } from 'yaml'
import { seedBrowserProfile } from './run.mjs'

test('固定 SDK 的真实配套插件与历史种子可以初始化', async () => {
  const root = await mkdtemp(path.join(tmpdir(), 'auto-mas-history-check-'))
  try {
    await seedBrowserProfile(root, { real: false, inPlace: false })
    assert.ok((await readFile(path.join(root, 'data', 'history.db'))).length > 0)
    assert.ok((await readdir(path.join(root, 'history'))).length > 0)
    const pluginRegistry = parse(
      await readFile(path.join(root, 'config', 'plugin_registry.yaml'), 'utf8')
    )
    const enabledPlugins = Object.values(pluginRegistry.data)
      .map(({ info }) => info)
      .filter(({ enabled }) => enabled)
    for (const name of [
      'general_adapter',
      'maa_adapter',
      'src_adapter',
      'bettergi_adapter',
      'whimbox_adapter',
    ]) {
      assert.ok(enabledPlugins.some(({ plugin_name }) => plugin_name === name))
    }
    const okww = enabledPlugins.find(({ plugin_name }) => plugin_name === 'okww_adapter')
    assert.ok(okww)
    if (process.env.AUTO_MAS_E2E_OKWW_WHEEL?.trim()) {
      assert.equal(okww.source, 'installed')
    }
    const baah = enabledPlugins.find(({ plugin_name }) => plugin_name === 'baah_adapter')
    if (process.env.AUTO_MAS_E2E_BAAH_WHEEL?.trim()) {
      assert.equal(baah?.source, 'installed')
    }
    const oknte = enabledPlugins.find(({ plugin_name }) => plugin_name === 'oknte_adapter')
    if (
      (process.env.AUTO_MAS_E2E_EXTRA_WHEELS ?? '')
        .split(path.delimiter)
        .some(wheel => /^auto_mas_oknte_adapter-.*\.whl$/.test(path.basename(wheel)))
    ) {
      assert.equal(oknte?.source, 'installed')
    }
    const extraWheels = (process.env.AUTO_MAS_E2E_EXTRA_WHEELS ?? '').split(path.delimiter)
    for (const name of [
      'mumu_adapter',
      'ldplayer_adapter',
      'mod_avd_adapter',
      'general_emulator_adapter',
      'win_process_adapter',
    ]) {
      if (process.platform !== 'win32' && name !== 'general_emulator_adapter') {
        continue
      }
      if (extraWheels.some(wheel => path.basename(wheel).startsWith(`auto_mas_${name}-`))) {
        const game = enabledPlugins.find(plugin => plugin.plugin_name === name)
        assert.equal(game?.source, 'installed', `${name} 应从提供的 wheel 启用`)
      }
    }
    const maaEnd = enabledPlugins.find(({ plugin_name }) => plugin_name === 'maaend_adapter')
    if (process.env.AUTO_MAS_E2E_MAAEND_WHEEL?.trim()) {
      assert.equal(maaEnd?.source, 'installed')
    }
    if (
      (process.env.AUTO_MAS_E2E_EXTRA_WHEELS ?? '').trim() ||
      process.env.AUTO_MAS_E2E_MAAEND_WHEEL?.trim() ||
      process.env.AUTO_MAS_E2E_OKWW_WHEEL?.trim() ||
      process.env.AUTO_MAS_E2E_BAAH_WHEEL?.trim()
    ) {
      const manifest = JSON.parse(
        await readFile(path.join(root, 'plugins', 'pypi', 'e2e-wheel-manifest.json'), 'utf8')
      )
      for (const item of manifest) {
        if (!item.plugin_id) continue
        const plugin = enabledPlugins.find(({ plugin_name }) => plugin_name === item.plugin_id)
        assert.ok(plugin, `${item.plugin_id} 必须实际启用`)
        assert.equal(plugin.source, 'installed', `${item.plugin_id} 应来自提供的 wheel`)
        assert.equal(plugin.package_name.replaceAll('_', '-').toLowerCase(), item.package)
        assert.equal(plugin.version, item.version)
      }
    }
    const sourceRoot = process.env.AUTO_MAS_E2E_PLUGIN_PROJECTS?.trim()
    if (sourceRoot) {
      const entries = await readdir(sourceRoot, { withFileTypes: true })
      const projects = entries.some(entry => entry.name === 'pyproject.toml')
        ? [sourceRoot]
        : entries
            .filter(entry => entry.isDirectory() || entry.isSymbolicLink())
            .map(entry => path.join(sourceRoot, entry.name))
      for (const project of projects) {
        let declaration
        try {
          declaration = await readFile(path.join(project, 'pyproject.toml'), 'utf8')
        } catch (error) {
          if (error.code !== 'ENOENT') throw error
          continue
        }
        const keywords = parseToml(declaration).project?.keywords ?? []
        const id = keywords.find(keyword => keyword.startsWith('auto-mas-id:'))
        const name = id?.slice('auto-mas-id:'.length)
        if (
          [
            'maaend_adapter',
            'oknte_adapter',
            'general_adapter',
            'okww_adapter',
            'mumu_adapter',
            'ldplayer_adapter',
            'mod_avd_adapter',
            'general_emulator_adapter',
            'win_process_adapter',
          ].includes(name)
        ) {
          assert.ok(
            enabledPlugins.some(plugin => plugin.plugin_name === name && plugin.source === 'local'),
            `${name} 应从提供的源码启用`
          )
        }
      }
    }
  } finally {
    await rm(root, { recursive: true, force: true })
  }
})
