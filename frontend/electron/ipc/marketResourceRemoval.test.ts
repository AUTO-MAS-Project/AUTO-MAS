import * as fs from 'node:fs'
import * as os from 'node:os'
import * as path from 'node:path'
import { EventEmitter } from 'node:events'
import { afterAll, beforeAll, describe, expect, it, vi } from 'vite-plus/test'
import AdmZip from 'adm-zip'

const native = vi.hoisted(() => ({
  root: '',
  handlers: new Map<string, (...args: unknown[]) => unknown>(),
  fork: vi.fn(),
  failSourceRename: false,
  sourceRenameFailures: 0,
  send: vi.fn(),
}))
vi.mock('fs', async importOriginal => {
  const actual = await importOriginal<typeof fs>()
  return {
    ...actual,
    renameSync: (oldPath: fs.PathLike, newPath: fs.PathLike) => {
      if (
        native.failSourceRename &&
        String(newPath) === path.join(native.root, 'appearance-sources.json')
      ) {
        native.sourceRenameFailures += 1
        throw Object.assign(new Error('fixture source record busy'), { code: 'EACCES' })
      }
      return actual.renameSync(oldPath, newPath)
    },
  }
})
vi.mock('electron', () => ({
  app: { getPath: () => native.root },
  BrowserWindow: {
    getAllWindows: () => [{ isDestroyed: () => false, webContents: { send: native.send } }],
  },
  ipcMain: {
    handle: (key: string, fn: (...args: unknown[]) => unknown) => native.handlers.set(key, fn),
  },
  net: {},
  utilityProcess: { fork: native.fork },
}))
vi.mock('../services/logger', () => ({
  getLogger: () => ({ warn: vi.fn(), info: vi.fn(), error: vi.fn() }),
}))
vi.mock('../services/environmentService', () => ({ getAppRoot: () => native.root }))
vi.mock('../services/appearanceAnalytics', () => ({
  observePackageRemoval: (_kind: string, run: () => unknown) => run(),
}))

const { registerAppearanceHandlers } = await import('./appearanceHandlers')
const { registerMascotHandlers } = await import('./mascotHandlers')
const { setAppearanceSource, readAppearanceSources, removeAppearanceSource } =
  await import('../services/onlineAppearanceService')
const { importAppearancePackage, getAppearance } = await import('../services/appearanceService')
const { importMascotPackage, listMascots } = await import('../services/mascotPackageService')

const invoke = (key: string, ...args: unknown[]) => native.handlers.get(key)!({}, ...args)
const record = (kind: 'theme' | 'mascot', fileKey = 'remote', versionNo = 2) => ({
  origin: 'https://data.auto-mas.top',
  projectKey: 'auto-mas',
  categoryKey: kind,
  fileKey,
  versionNo,
  sha256: 'a'.repeat(64),
  installedAt: new Date().toISOString(),
})
const target = (name: string) => ({ fileKey: 'remote', versionNo: 2, name })
const expected = target('replacement')
const configPath = () => path.join(native.root, 'config', 'frontend_config.json')
const setConfig = (patch: object) => fs.writeFileSync(configPath(), JSON.stringify(patch))
const readConfig = () => JSON.parse(fs.readFileSync(configPath(), 'utf8'))

function themeZip(name: string) {
  const zip = new AdmZip()
  zip.addFile(
    'theme.json',
    Buffer.from(
      JSON.stringify({
        formatVersion: 1,
        id: 'example',
        name,
        mode: 'light',
        tokens: { colorPrimary: '#1677ff' },
      })
    )
  )
  const file = path.join(native.root, name + '.zip')
  zip.writeZip(file)
  return file
}

beforeAll(() => {
  native.root = fs.mkdtempSync(path.join(os.tmpdir(), 'mas-market-removal-'))
  fs.mkdirSync(path.dirname(configPath()), { recursive: true })
  setConfig({})
  registerAppearanceHandlers({ online: { cacheDir: () => path.join(native.root, 'cache') } })
  registerMascotHandlers(() => {})
})
afterAll(() => fs.rmSync(native.root, { recursive: true, force: true }))

describe('market resource removal targets the current local installation', () => {
  it('rejects a stale source after a same-ID local replacement and does not clear selection', async () => {
    expect((await importAppearancePackage(native.root, themeZip('market'), true)).success).toBe(
      true
    )
    setAppearanceSource(native.root, 'example', record('theme'))
    expect(
      (await importAppearancePackage(native.root, themeZip('replacement'), true)).success
    ).toBe(true)
    removeAppearanceSource(native.root, 'example')
    setConfig({ appearanceId: 'example', themeMode: 'dark', themeColor: 'blue' })
    const result = await invoke('appearance:remove', 'example', expected)
    expect(result).toMatchObject({ success: false })
    expect(getAppearance(native.root, 'example')?.name).toBe('replacement')
    expect(readConfig().appearanceId).toBe('example')
  })

  it('does not treat an old persisted source as authority for a replaced manifest', async () => {
    expect((await importAppearancePackage(native.root, themeZip('same-name'), true)).success).toBe(
      true
    )
    const old = record('theme')
    setAppearanceSource(native.root, 'example', old)
    // Actual installer writes the manifest afresh, even when a ZIP uses an old timestamp.
    await vi.waitFor(() => expect(Date.now()).toBeGreaterThan(Date.parse(old.installedAt)))
    const replacement = themeZip('same-name')
    const child = new EventEmitter() as EventEmitter & {
      postMessage: ReturnType<typeof vi.fn>
      kill: ReturnType<typeof vi.fn>
    }
    child.postMessage = vi.fn()
    child.kill = vi.fn()
    native.fork.mockClear().mockReturnValueOnce(child)
    const pending = Promise.resolve(invoke('appearance:import', replacement, true))
    await vi.waitFor(() => expect(native.fork).toHaveBeenCalled())
    child.emit('spawn')
    const result = await importAppearancePackage(native.root, replacement, true)
    expect(result.success).toBe(true)
    child.emit('message', { operation: 'import-theme', value: result })
    native.failSourceRename = true
    try {
      child.emit('exit')
      expect(await pending).toMatchObject({ success: true })
    } finally {
      native.failSourceRename = false
    }
    expect(native.sourceRenameFailures).toBe(1)
    // The existing handler logged the write failure and returned successful import, leaving the old record.
    expect(readAppearanceSources(native.root).example).toEqual(old)
    expect(
      Math.floor(
        fs.statSync(path.join(native.root, 'appearances', 'example', 'theme.json')).mtimeMs
      )
    ).toBeGreaterThan(Date.parse(old.installedAt))
    expect(await invoke('appearance:remove', 'example', target('same-name'))).toMatchObject({
      success: false,
    })
    expect(getAppearance(native.root, 'example')?.name).toBe('same-name')
  })

  it('removes a matching theme, clears its source and falls back from active selection', async () => {
    expect((await importAppearancePackage(native.root, themeZip('active'), true)).success).toBe(
      true
    )
    setAppearanceSource(native.root, 'example', record('theme'))
    setConfig({
      appearanceId: 'example',
      themeMode: 'dark',
      themeColor: 'blue',
      desktopMascotId: 'keep',
    })
    expect(await invoke('appearance:remove', 'example', target('active'))).toMatchObject({
      success: true,
    })
    expect(getAppearance(native.root, 'example')).toBeNull()
    expect(readAppearanceSources(native.root).example).toBeUndefined()
    expect(readConfig()).toMatchObject({
      appearanceId: null,
      themeMode: 'dark',
      themeColor: 'blue',
      desktopMascotId: 'keep',
    })
    expect(native.send).toHaveBeenCalledWith('appearance-changed')
    expect(await invoke('appearance:remove', 'example', expected)).toMatchObject({ success: false })
    expect(await invoke('appearance:remove', 'builtin:ptilopsis', expected)).toMatchObject({
      success: false,
    })
  })

  it('rejects a different file/version and preserves normal settings removal without a market target', async () => {
    expect(
      (await importAppearancePackage(native.root, themeZip('other-market'), true)).success
    ).toBe(true)
    setAppearanceSource(native.root, 'example', record('theme', 'other', 3))
    expect(await invoke('appearance:remove', 'example', expected)).toMatchObject({ success: false })
    expect(
      await invoke('appearance:remove', 'example', { fileKey: 'other', versionNo: 2 })
    ).toMatchObject({ success: false })
    expect(await invoke('appearance:remove', 'example', null)).toMatchObject({ success: false })
    expect(getAppearance(native.root, 'example')?.name).toBe('other-market')
    expect(await invoke('appearance:remove', 'example')).toMatchObject({ success: true })
  })

  it('does not remove a replacement while its import worker still owns the directory and source mutation is pending', async () => {
    expect(
      (await importAppearancePackage(native.root, themeZip('pending-market'), true)).success
    ).toBe(true)
    setAppearanceSource(native.root, 'example', record('theme'))
    const replacement = themeZip('pending-replacement')
    const child = new EventEmitter() as EventEmitter & {
      postMessage: ReturnType<typeof vi.fn>
      kill: ReturnType<typeof vi.fn>
    }
    child.postMessage = vi.fn()
    child.kill = vi.fn()
    native.fork.mockReturnValueOnce(child)
    const pending = Promise.resolve(invoke('appearance:import', replacement, true))
    await vi.waitFor(() => expect(native.fork).toHaveBeenCalled())
    child.emit('spawn')
    const result = await importAppearancePackage(native.root, replacement, true)
    expect(result.success).toBe(true)
    expect(readAppearanceSources(native.root).example?.fileKey).toBe('remote')
    child.emit('message', { operation: 'import-theme', value: result })
    try {
      expect(
        await invoke('appearance:remove', 'example', target('pending-replacement'))
      ).toMatchObject({ success: false })
      expect(getAppearance(native.root, 'example')?.name).toBe('pending-replacement')
    } finally {
      child.emit('exit')
      await pending
    }
    expect(readAppearanceSources(native.root).example).toBeUndefined()
    expect(getAppearance(native.root, 'example')?.name).toBe('pending-replacement')
  })

  it('removes only the matching mascot and preserves the theme and existing fallback selection', async () => {
    const zip = new AdmZip()
    zip.addFile(
      'mascot.json',
      Buffer.from(
        JSON.stringify({
          formatVersion: 1,
          id: 'example',
          name: 'Pet',
          mascot: { path: 'assets/pet.png', width: 16 },
        })
      )
    )
    zip.addFile(
      'assets/pet.png',
      Buffer.from(
        'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGNgYGD4DwABBAEAX+XDSwAAAABJRU5ErkJggg==',
        'base64'
      )
    )
    const file = path.join(native.root, 'pet.zip')
    zip.writeZip(file)
    expect((await importMascotPackage(native.root, file, true)).success).toBe(true)
    setAppearanceSource(native.root, 'example', record('mascot'), undefined, 'mascot')
    setConfig({ appearanceId: 'example', desktopMascotId: 'example' })
    expect(
      await invoke('mascot:remove', 'example', { fileKey: 'other', versionNo: 2 })
    ).toMatchObject({ success: false })
    expect(listMascots(native.root).map(x => x.id)).toContain('example')
    expect(await invoke('mascot:remove', 'example', target('Pet'))).toMatchObject({ success: true })
    expect(listMascots(native.root)).toEqual([])
    expect(readAppearanceSources(native.root, undefined, 'mascot').example).toBeUndefined()
    expect(readConfig()).toMatchObject({ appearanceId: 'example', desktopMascotId: null })
    expect(getAppearance(native.root, 'example')).not.toBeNull()
  })
})
