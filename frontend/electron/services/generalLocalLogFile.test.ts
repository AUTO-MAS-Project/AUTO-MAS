import { mkdtemp, mkdir, rm, symlink, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import { checkGeneralLocalLogFile } from './generalLocalLogFile'

describe('General log file picker', () => {
  let temp: string, local: string, script: string, roaming: string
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

  it('accepts a regular file in Local and rejects unrelated roots', async () => {
    expect(await checkGeneralLocalLogFile(path.join(local, 'run.log'), local)).toBe(true)
    for (const dir of [script, roaming]) {
      expect(await checkGeneralLocalLogFile(path.join(dir, 'run.log'), local)).toBe(false)
    }
  })

  it('rejects sibling prefixes, directories, nonexistent paths and junction targets outside Local', async () => {
    await symlink(roaming, path.join(local, 'link'), 'junction')
    for (const file of [
      path.join(local + 'Backup', 'run.log'),
      local,
      path.join(local, 'absent.log'),
      path.join(local, 'link', 'run.log'),
    ]) {
      expect(await checkGeneralLocalLogFile(file, local)).toBe(false)
    }
    expect(await checkGeneralLocalLogFile(path.join(local, 'run.log'), '')).toBeNull()
    expect(
      await checkGeneralLocalLogFile(path.join(local, 'run.log'), path.parse(local).root)
    ).toBeNull()
  })
})
