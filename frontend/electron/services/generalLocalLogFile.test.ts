import { mkdtemp, mkdir, rm, symlink, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import {
  generalLogPathRelation,
  generalPathLocation,
  pickGeneralLogFile,
} from '../../src/modules/scripts/edit/Script/generalScriptPaths'
import { checkGeneralLocalLogFile } from './generalLocalLogFile'

describe('General log file picker', () => {
  let temp: string, local: string, script: string, roaming: string
  const pick = (file: string | null, root = script) =>
    pickGeneralLogFile(
      {
        selectFile: async () => (file ? [file] : []),
        checkGeneralLocalLogFile: file => checkGeneralLocalLogFile(file, local),
      },
      root,
      roaming
    )
  beforeEach(async () => {
    temp = await mkdtemp(path.join(tmpdir(), 'mas-log-'))
    local = path.join(temp, 'redirected', 'local')
    script = path.join(temp, 'script')
    roaming = path.join(temp, 'profile', 'roaming')
    for (const dir of [local, script, roaming, local + 'Backup']) {
      await mkdir(dir, { recursive: true })
      await writeFile(path.join(dir, 'run.log'), 'done')
    }
  })
  afterEach(async () => {
    await rm(temp, { recursive: true, force: true })
  })

  it('admits the added root only for logs and preserves the old picker roots', async () => {
    for (const dir of [local, script, roaming]) {
      const file = path.join(dir, 'run.log')
      expect(await pick(file)).toEqual({ status: 'selected', path: file.replace(/\\/g, '/') })
      expect(generalPathLocation(script, roaming, file)).toBe(dir === local ? 'outside' : 'allowed')
    }
    expect((await pick(path.join(local, 'run.log'), '.')).status).toBe('missing-root')
    expect((await pick(null)).status).toBe('canceled')
  })

  it('relocates only logs from the previous script root, not external paths from the picker or backend', () => {
    const root = 'D:/Games/Old'
    for (const external of [
      '//filesrv/profile/local/logs/run.log',
      String.raw`\\filesrv\profile\local\logs\run.log`,
      'C:/Profiles/Local/logs/run.log',
      'D:/Games/OldBackup/run.log',
    ])
      expect(generalLogPathRelation(root, external)).toBe('')
    expect(generalLogPathRelation(root, 'd:\\Games\\Old\\logs\\run.log')).toBe('logs/run.log')
    expect(generalLogPathRelation(root, 'logs/run.log')).toBe('logs/run.log')
  })

  it('rejects sibling prefixes, directories, nonexistent paths and junction targets outside Local', async () => {
    await symlink(roaming, path.join(local, 'link'), 'junction')
    for (const file of [
      path.join(local + 'Backup', 'run.log'),
      local,
      path.join(local, 'absent.log'),
      path.join(local, 'link', 'run.log'),
    ]) {
      expect((await pick(file)).status).toBe('outside-local')
    }
    expect(await checkGeneralLocalLogFile(path.join(local, 'run.log'), '')).toBeNull()
    expect(
      await checkGeneralLocalLogFile(path.join(local, 'run.log'), path.parse(local).root)
    ).toBeNull()
  })
})
