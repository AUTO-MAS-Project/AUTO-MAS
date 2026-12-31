import { spawn } from 'node:child_process'
import assert from 'node:assert/strict'
import {
  cp,
  lstat,
  mkdir,
  mkdtemp,
  readFile,
  readdir,
  realpath,
  rm,
  writeFile,
} from 'node:fs/promises'
import { createRequire } from 'node:module'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { parse, stringify } from 'yaml'

const frontendRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const repositoryRoot = path.resolve(frontendRoot, '..')
const require = createRequire(import.meta.url)
const isPathInside = (parent, candidate) => {
  const relative = path.relative(parent, candidate)
  return relative === '' || (!relative.startsWith('..') && !path.isAbsolute(relative))
}
const configuredTempParent = path.resolve(tmpdir())
const tempBase = isPathInside(frontendRoot, configuredTempParent)
  ? path.dirname(repositoryRoot)
  : configuredTempParent
const supportedScriptTypes = new Set([
  'MaaConfig',
  'GeneralConfig',
  'OkwwConfig',
  'OkNteConfig',
  'SrcConfig',
  'MaaEndConfig',
  'MaaFWConfig',
  'M9AConfig',
  'HSRConfig',
  'BetterGIConfig',
  'ZzzOdConfig',
  'BAAHConfig',
  'WhimboxConfig',
  'MSSConfig',
])
const embeddedScriptTypes = new Set(['MaaFWConfig', 'M9AConfig', 'MSSConfig'])

const planSelectionByScriptType = {
  MaaConfig: { fields: ['StageMode'], type: 'MaaPlanConfig' },
  MaaEndConfig: { fields: ['SanityMode', 'AutoEssenceMode'], type: 'MaaEndPlanConfig' },
  MSSConfig: { fields: ['PlanMode'], type: 'MSSPlanConfig' },
  OkwwConfig: { fields: ['PlanMode'], type: 'OkwwPlanConfig' },
  OkNteConfig: { fields: ['PlanMode'], type: 'OkNtePlanConfig' },
}

const defaultRealRunLockPath =
  process.platform === 'win32'
    ? path.join(
        process.env.SystemRoot ?? 'C:\\Windows',
        'Temp',
        'AUTO-MAS',
        'auto-mas-e2e-real.lock'
      )
    : path.join(tempBase, 'auto-mas-e2e-real.lock')

export async function acquireRealRunLock(lockPath = defaultRealRunLockPath) {
  await mkdir(path.dirname(lockPath), { recursive: true })
  try {
    await writeFile(lockPath, `${process.pid}\n`, { flag: 'wx' })
  } catch (error) {
    if (error.code !== 'EEXIST') throw error
    let ownerPid = 0
    try {
      ownerPid = Number.parseInt((await readFile(lockPath, 'utf8')).trim(), 10)
    } catch {
      // Lock creation may still be in progress; keep the lock rather than racing it.
    }
    if (ownerPid > 0 && ownerPid !== process.pid) {
      try {
        process.kill(ownerPid, 0)
      } catch (probeError) {
        if (probeError.code === 'ESRCH') {
          // ponytail: 强制终止后的锁需人工确认；无人值守运行时再升级为租约锁。
          throw new Error('发现上次中断留下的真实 E2E 锁；确认没有真实测试运行后手动删除锁文件')
        }
      }
    }
    throw new Error('已有本机真实 E2E 正在运行，请等待其完成或清理残留锁文件')
  }
  return async () => {
    try {
      if (Number.parseInt((await readFile(lockPath, 'utf8')).trim(), 10) === process.pid) {
        await rm(lockPath, { force: true })
      }
    } catch (error) {
      if (error.code !== 'ENOENT') throw error
    }
  }
}

const configFiles = {
  ScriptConfig: 'scripts.yaml',
  EmulatorConfig: 'emulators.yaml',
  GameConfig: 'games.yaml',
  PlanConfig: 'plans.yaml',
}

// 已升级的数据根只读 YAML；旧 JSON 只用于尚未完成迁移的数据根。
const readConfig = async (directory, name) => {
  let file = path.join(directory, configFiles[name])
  let details
  try {
    details = await lstat(file)
  } catch (error) {
    if (error.code !== 'ENOENT') throw error
    let migration
    try {
      migration = JSON.parse(
        await readFile(path.join(directory, '.config-migration-v2.json'), 'utf8')
      )
    } catch (recordError) {
      if (recordError.code !== 'ENOENT') throw recordError
    }
    if (migration?.complete === true) {
      throw new Error(`已升级的 E2E 配置缺少 ${configFiles[name]}，请先在应用中恢复配置`)
    }
    file = path.join(directory, `${name}.json`)
  }
  try {
    details ??= await lstat(file)
    if (details.isSymbolicLink() || !details.isFile()) throw new Error('invalid file')
    const text = (await readFile(file, 'utf8')).replace(/^\uFEFF/, '')
    const value = file.endsWith('.yaml') ? parse(text) : JSON.parse(text)
    if (!value || typeof value !== 'object' || Array.isArray(value)) {
      throw new Error('invalid document')
    }
    return { filename: path.basename(file), value }
  } catch {
    throw new Error(
      `无法读取 E2E 配置 ${path.basename(file)}：不存在、为空或格式无效。先在本机应用里配好一个用户；在 worktree 里跑时用 AUTO_MAS_E2E_TEMPLATE_ROOT 指向你的主检出目录`
    )
  }
}

export const readRealScripts = async sourceRoot =>
  (await readConfig(path.join(path.resolve(sourceRoot), 'config'), 'ScriptConfig')).value

const collectionOrder = collection => collection.order ?? collection.instances ?? []
const collectionValue = (collection, id) => (collection.data ?? collection)[id]

const selectEntries = (collection, ids, expectedType) => {
  const remaining = new Set(ids)
  const order = []
  const members = []
  for (const entry of collectionOrder(collection)) {
    if (!remaining.delete(entry.uid)) continue
    const value = collectionValue(collection, entry.uid)
    if (!value) throw new Error('所选 E2E 配置项不存在')
    if (expectedType && entry.type !== expectedType) {
      throw new Error(`所选 E2E 计划表类型不匹配，需要 ${expectedType}`)
    }
    order.push(entry)
    members.push([entry.uid, value])
  }
  if (remaining.size) throw new Error('所选 E2E 配置项不存在')
  const data = Object.fromEntries(members)
  return collection.order ? { order, data } : { instances: order, ...data }
}

// 优先使用现行字段。若同一托管同时保存新旧字段，后续只保留选中的集合。
const userCollections = script =>
  [
    [script, 'users'],
    [script, 'UserData'],
    [script?.SubConfigsInfo, 'users'],
    [script?.SubConfigsInfo, 'UserData'],
  ].flatMap(([owner, key]) => (owner?.[key] == null ? [] : [{ owner, key, value: owner[key] }]))

const selectConfigEntries = async (directory, name, ids, expectedType) => {
  const config = await readConfig(directory, name)
  return { ...config, value: selectEntries(config.value, ids, expectedType) }
}

const uuidPattern = /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i
const describeSelection = candidate =>
  `${candidate.accountName}（${candidate.scriptType} 脚本 ${candidate.scriptId} / 用户 ${candidate.userId}）`

// 开发者在应用里调好的第一个已启用用户就是默认真实 E2E 目标，避免为跑一次测试再抄三个 UUID。
export const listRealCandidates = scriptConfig => {
  const candidates = []
  for (const instance of collectionOrder(scriptConfig)) {
    if (!supportedScriptTypes.has(instance.type)) continue
    const script = collectionValue(scriptConfig, instance.uid)
    const users = userCollections(script)[0]?.value ?? {}
    for (const entry of collectionOrder(users)) {
      const info = collectionValue(users, entry.uid)?.Info
      if (info?.Status !== true || !info.Name?.trim()) continue
      candidates.push({
        scriptId: instance.uid,
        scriptType: instance.type,
        userId: entry.uid,
        accountName: info.Name,
      })
    }
  }
  return candidates
}

const resolveRealSelection = (candidates, requested) => {
  const matched = candidates.filter(
    candidate =>
      (!requested.scriptId || candidate.scriptId === requested.scriptId) &&
      (!requested.userId || candidate.userId === requested.userId) &&
      (!requested.accountName || candidate.accountName === requested.accountName)
  )
  const hint = '用 AUTO_MAS_E2E_SCRIPT_ID / AUTO_MAS_E2E_USER_ID / AUTO_MAS_E2E_ACCOUNT_NAME 指定'
  if (matched.length === 0) {
    const asked = [requested.scriptId, requested.userId, requested.accountName].filter(Boolean)
    throw new Error(
      candidates.length === 0
        ? '本机 config 里没有已启用的脚本用户；先在应用里添加一个用户，或指定 AUTO_MAS_E2E_* 变量'
        : `本机 config 里没有匹配${asked.length > 0 ? `（${asked.join(' / ')}）` : ''}的已启用用户；${hint}`
    )
  }
  if (matched.length > 1) {
    const preview = matched.slice(0, 5).map(candidate => `  - ${describeSelection(candidate)}`)
    if (matched.length > preview.length)
      preview.push(`  … 另有 ${matched.length - preview.length} 个`)
    console.warn(
      `[e2e] 本机有 ${matched.length} 个可用用户，默认用第一个：${describeSelection(matched[0])}。${hint}\n${preview.join('\n')}`
    )
  }
  return matched[0]
}

// 计划引用按分组读取：MAA 现行格式把 StageMode 放在 Stage，其余专项与旧格式在 Info。
const readPlanId = (user, field) => {
  for (const group of ['Stage', 'Info']) {
    const value = user?.[group]?.[field]
    if (typeof value === 'string' && !['Fixed', 'Native', '-', ''].includes(value)) return value
  }
  return undefined
}

/**
 * 解析这一次真实 E2E 的目标脚本与用户。
 *
 * 隔离模式用它决定要往临时数据根复制什么，就地模式用它校验开发者自己的数据根；
 * 未指定 AUTO_MAS_E2E_* 时取本机第一个已启用用户。
 */
export async function resolveRealTarget(sourceRoot, env) {
  const sourceConfig = path.join(path.resolve(sourceRoot), 'config')
  const scripts = await readConfig(sourceConfig, 'ScriptConfig')
  const requested = {
    scriptId: env.AUTO_MAS_E2E_SCRIPT_ID?.trim() ?? '',
    userId: env.AUTO_MAS_E2E_USER_ID?.trim() ?? '',
    accountName: env.AUTO_MAS_E2E_ACCOUNT_NAME?.trim() ?? '',
  }
  const selection =
    requested.scriptId && requested.userId && requested.accountName
      ? requested
      : resolveRealSelection(listRealCandidates(scripts.value), requested)
  const problems = []
  for (const [key, value] of [
    ['SCRIPT_ID', selection.scriptId],
    ['USER_ID', selection.userId],
  ]) {
    if (!uuidPattern.test(value)) problems.push(`AUTO_MAS_E2E_${key} 必须是配置 UUID`)
  }
  if (!selection.accountName) problems.push('缺少 AUTO_MAS_E2E_ACCOUNT_NAME')
  if (problems.length > 0) throw new Error(`真实 E2E 目标配置不完整: ${problems.join('；')}`)

  const selectedScripts = selectEntries(scripts.value, [selection.scriptId])
  const script = collectionValue(selectedScripts, selection.scriptId)
  const scriptType = collectionOrder(selectedScripts)[0].type
  if (!supportedScriptTypes.has(scriptType)) {
    throw new Error(`真实 E2E 尚未登记专项类型 ${scriptType}，请由专项作者补充适配`)
  }
  const users = selectEntries(userCollections(script)[0]?.value ?? {}, [selection.userId])
  const account = collectionValue(users, selection.userId)
  if (account.Info?.Name !== selection.accountName || account.Info?.Status !== true) {
    throw new Error('所选用户名称不匹配或用户未启用')
  }
  // 现行账号仅 @parent 借用托管；缺少 game 分组的历史配置仍由启动升级处理。
  const selectedBinding =
    account.game?.game_id === '@parent' ? script.game : (account.game ?? script.game)
  const gameId =
    selectedBinding?.game_id && selectedBinding.game_id !== '-' ? selectedBinding.game_id : ''
  // L2 仍独立准备托管资源，隔离副本同时保留两层实际引用，不能只复制账号目标。
  const gameIds = [...new Set([script.game?.game_id, account.game?.game_id])].filter(
    id => id && id !== '-' && id !== '@parent'
  )
  const games = gameIds.length
    ? await selectConfigEntries(sourceConfig, 'GameConfig', gameIds)
    : undefined
  const usesManagedEmulator =
    games && collectionValue(games.value, gameId)?.info?.type === 'emulator'
  const binding = selectedBinding
    ? {
        Id: usesManagedEmulator ? gameId : '-',
        Index: usesManagedEmulator ? selectedBinding.device_id : '-',
      }
    : ['GeneralConfig', 'MaaEndConfig'].includes(scriptType)
      ? { Id: script.Game?.EmulatorId, Index: script.Game?.EmulatorIndex }
      : script.Emulator
  const emulatorConfigId = typeof binding?.Id === 'string' && binding.Id !== '-' ? binding.Id : ''
  // 通用脚本可保留未使用的绑定；复制引用，但只为启用了模拟器游戏的目标启动实例。
  const usesEmulator =
    scriptType !== 'GeneralConfig' ||
    (script.Game?.Enabled === true && script.Game?.Type === 'Emulator')
  const emulatorId = usesEmulator ? emulatorConfigId : ''
  const emulatorIndex =
    !usesEmulator || binding?.Index == null || binding.Index === '-' ? '' : String(binding.Index)
  if (Boolean(emulatorId) !== Boolean(emulatorIndex)) {
    throw new Error('所选脚本的模拟器绑定不完整')
  }
  if (emulatorId) {
    if (!uuidPattern.test(emulatorId)) throw new Error('所选脚本的模拟器 ID 无效')
    if (!(selectedBinding ? uuidPattern.test(emulatorIndex) : /^\d+$/.test(emulatorIndex))) {
      throw new Error('模拟器设备标识无效')
    }
    if (env.AUTO_MAS_E2E_EMULATOR_ID && env.AUTO_MAS_E2E_EMULATOR_ID !== emulatorId) {
      throw new Error('所选脚本绑定的模拟器与 E2E 目标不一致')
    }
    if (env.AUTO_MAS_E2E_EMULATOR_INDEX && env.AUTO_MAS_E2E_EMULATOR_INDEX !== emulatorIndex) {
      throw new Error('所选脚本绑定的模拟器与 E2E 目标不一致')
    }
  }
  return {
    sourceConfig,
    scripts: { ...scripts, value: selectedScripts },
    script,
    scriptType,
    users,
    emulatorConfigId,
    games,
    emulatorId,
    emulatorIndex,
    scriptId: selection.scriptId,
    userId: selection.userId,
    accountName: selection.accountName,
  }
}

export async function seedRealProfile(sourceRoot, dataRoot, env) {
  sourceRoot = path.resolve(sourceRoot)
  const resolved = await resolveRealTarget(sourceRoot, env)
  const {
    sourceConfig,
    scripts,
    script,
    scriptType,
    users,
    emulatorConfigId,
    emulatorId,
    emulatorIndex,
    scriptId,
    userId,
  } = resolved
  const [selectedUsers, ...otherUsers] = userCollections(script)
  selectedUsers.owner[selectedUsers.key] = users
  for (const { owner, key } of otherUsers) delete owner[key]
  const user = collectionValue(users, userId)
  // 移除所有通知配置，避免测试发送真实通知
  for (const key of Object.keys(user)) {
    if (key.includes('Notify')) delete user[key]
  }
  if (user.SubConfigsInfo) {
    for (const key of Object.keys(user.SubConfigsInfo)) {
      if (key.includes('Notify')) delete user.SubConfigsInfo[key]
    }
  }

  const selectedConfig = [scripts]
  if (resolved.games) {
    selectedConfig.push(resolved.games)
  } else if (emulatorConfigId) {
    selectedConfig.push(
      await selectConfigEntries(sourceConfig, 'EmulatorConfig', [emulatorConfigId])
    )
  }
  const planSelection = planSelectionByScriptType[scriptType]
  const planIds = planSelection?.fields.map(field => readPlanId(user, field)).filter(Boolean)
  if (planIds?.length) {
    selectedConfig.push(
      await selectConfigEntries(sourceConfig, 'PlanConfig', planIds, planSelection.type)
    )
  }
  // 以实际读取的文件名决定格式。混用 JSON 和 YAML 的数据根要先完成迁移。
  const yaml = scripts.filename.endsWith('.yaml')
  if (selectedConfig.some(({ filename }) => filename.endsWith('.yaml') !== yaml)) {
    throw new Error('E2E 配置迁移尚未完成，请先正常启动应用完成迁移')
  }
  const targetConfig = path.join(dataRoot, 'config')
  await mkdir(targetConfig, { recursive: true })
  for (const { filename, value } of selectedConfig) {
    await writeFile(
      path.join(targetConfig, filename),
      yaml ? stringify(value, { version: '1.1' }) : JSON.stringify(value, null, 2)
    )
  }
  if (yaml) {
    // 已迁移源中的“未选择”不能在隔离根再次解释为旧账号继承。
    let migration
    try {
      migration = JSON.parse(
        await readFile(path.join(sourceConfig, '.config-migration-v2.json'), 'utf8')
      )
    } catch (error) {
      if (error.code !== 'ENOENT') throw error
    }
    if (migration) {
      if (migration.version !== 2) throw new Error('源配置迁移记录版本无效')
      const state = migration.steps?.game_parent_binding?.state
      if (state === 'prepared') {
        throw new Error('源配置的游戏继承迁移尚未完成，请先正常启动应用完成迁移')
      }
      if (state === 'complete') {
        // 子集配置的摘要与源档案不同，只保留完成事实，不复制恢复路径与文件摘要。
        await writeFile(
          path.join(targetConfig, '.config-migration-v2.json'),
          JSON.stringify({
            version: 2,
            complete: true,
            steps: { game_parent_binding: { state: 'complete' } },
          })
        )
      }
    }
    // 当前 YAML 的隔离副本从 v2.0 启动，避免首次启动再次尝试 JSON 迁移。
    const { DatabaseSync } = await import('node:sqlite')
    await mkdir(path.join(dataRoot, 'data'), { recursive: true })
    const database = new DatabaseSync(path.join(dataRoot, 'data', 'data.db'))
    try {
      database.exec("CREATE TABLE version(v TEXT); INSERT INTO version VALUES('v2.0');")
    } finally {
      database.close()
    }
  }

  // 只复制 MAS 托管配置，不复制上次运行的 Temp 恢复事务、备份池或账号历史。
  // BetterGI 的用户配置副本由这些公开目录组成；安装根目录仍由专项配置指向本机已有安装。
  const copyDirectory = async relative => {
    const source = path.join(sourceRoot, relative)
    const inspect = async folder => {
      let entries
      try {
        const details = await lstat(folder)
        if (details.isSymbolicLink() || !details.isDirectory()) {
          throw new Error(`E2E 配置目录无效: ${relative}`)
        }
        entries = await readdir(folder, { withFileTypes: true })
      } catch (error) {
        if (error.code === 'ENOENT') return false
        throw error
      }
      for (const entry of entries) {
        if (entry.isSymbolicLink()) throw new Error(`E2E 配置目录禁止链接: ${relative}`)
        if (entry.isDirectory()) await inspect(path.join(folder, entry.name))
      }
      return true
    }
    if (!(await inspect(source))) return false
    const target = path.join(dataRoot, relative)
    await mkdir(path.dirname(target), { recursive: true })
    await cp(source, target, { recursive: true })
    return true
  }

  const dataOwners = scriptType === 'BetterGIConfig' ? [userId] : ['Default', userId]
  const dataDirectories =
    scriptType === 'BetterGIConfig'
      ? [
          'ConfigFile',
          'Infrastructure',
          'OneDragon',
          'ScriptGroup',
          'GlobalDomain',
          'GlobalStygian',
        ]
      : scriptType === 'OkNteConfig'
        ? ['ConfigFile', 'Infrastructure', 'QuickConfig']
        : ['ConfigFile', 'Infrastructure']
  for (const owner of dataOwners) {
    for (const directory of dataDirectories) {
      await copyDirectory(path.join('data', scriptId, owner, directory))
    }
  }
  if (embeddedScriptTypes.has(scriptType)) {
    await copyDirectory(
      path.join('data', 'mfw', scriptId.replaceAll('-', '').toLowerCase().slice(0, 12))
    )
  }
  if (scriptType === 'HSRConfig' && script.Game?.Platform === 'Cloud') {
    await copyDirectory(path.join('data', scriptId, userId, 'cloud-profile'))
  }
  return {
    emulatorId,
    emulatorIndex,
    scriptType,
    scriptId,
    userId,
    accountName: resolved.accountName,
  }
}

// 种子和 Playwright 都要先退出，父进程才可删除它们正在使用的解释器与工作目录。
async function waitForExit(child) {
  const interrupt = () => child.kill('SIGINT')
  process.on('SIGINT', interrupt)
  process.on('SIGTERM', interrupt)
  try {
    return await new Promise((resolve, reject) => {
      child.once('error', reject)
      child.once('exit', code => resolve(code ?? 1))
    })
  } finally {
    process.off('SIGINT', interrupt)
    process.off('SIGTERM', interrupt)
  }
}

async function runUv(args, cwd, env, label) {
  const child = spawn('uv', args, {
    cwd,
    stdio: 'inherit',
    windowsHide: true,
    env: { ...process.env, AUTO_MAS_ENV: 'development', ...env },
  })
  const code = await waitForExit(child)
  if (code !== 0) throw new Error(`${label}失败: ${code}`)
}

// 只在本轮临时目录同步宿主锁。插件会写入 purelib，不能与开发环境或 uv 缓存共享可写文件。
export async function prepareE2ePython(runRoot, { useInstalled = false } = {}) {
  const venv = path.join(runRoot, 'venv')
  const env = {
    AUTO_MAS_E2E_VENV: venv,
    UV_PROJECT_ENVIRONMENT: venv,
    VIRTUAL_ENV: venv,
    PYTHONPATH: '',
  }
  if (useInstalled) {
    // 就地档案和未指定种子的真实档案依赖开发者已安装的发行插件。空环境会把它们
    // 登记为已移除。只复制库，解释器和启动脚本由 uv 在临时目录生成。
    const source = await realpath(
      path.resolve(repositoryRoot, process.env.UV_PROJECT_ENVIRONMENT || '.venv')
    )
    const lib = process.platform === 'win32' ? 'Lib' : 'lib'
    assert((await lstat(path.join(source, 'pyvenv.cfg'))).isFile(), '需要已有的开发虚拟环境')
    assert(!isPathInside(source, await realpath(runRoot)), 'E2E 临时目录不能位于开发解释器内')
    await runUv(
      ['venv', '--python', source, venv],
      repositoryRoot,
      { ...env, PYTHONDONTWRITEBYTECODE: '1' },
      'E2E 解释器创建'
    )
    await cp(path.join(source, lib), path.join(venv, lib), {
      recursive: true,
      dereference: true,
      filter: file => path.basename(file) !== '__pycache__',
    })
  }
  await runUv(
    ['sync', '--locked', '--no-dev', '--link-mode', 'copy', ...(useInstalled ? ['--inexact'] : [])],
    repositoryRoot,
    env,
    'E2E 解释器准备'
  )
  return env
}

export async function seedBrowserProfile(dataRoot, { real, inPlace, pythonEnv }) {
  if (inPlace || real) return
  await seedPluginProfile(dataRoot, false, pythonEnv)
  // 宿主只在启动时加载新增的本地插件，运行中的源码监视仅登记元数据。
  await cp(
    path.join(repositoryRoot, 'examples', 'demo15'),
    path.join(dataRoot, 'plugins', 'demo15'),
    {
      recursive: true,
    }
  )
  await cp(
    path.join(repositoryRoot, 'examples', 'tool-plugin-template'),
    path.join(dataRoot, 'plugins', 'tool-plugin-template'),
    { recursive: true }
  )
}

export async function seedHistoryProfile(dataRoot, pythonEnv) {
  await runProfileSeed(dataRoot, 'history_seed.py', [], pythonEnv)
}

async function runProfileSeed(dataRoot, filename, args, env) {
  assert(env?.AUTO_MAS_E2E_VENV, 'E2E 种子必须使用本轮隔离环境')
  const script = path.join(frontendRoot, 'e2e', 'fixtures', filename)
  await runUv(
    ['run', '--project', repositoryRoot, '--no-sync', 'python', script, ...args],
    dataRoot,
    env,
    `E2E 种子 ${filename} 写入`
  )
}

export async function seedPluginProfile(dataRoot, pluginsOnly, pythonEnv) {
  const projects = process.env.AUTO_MAS_E2E_PLUGIN_PROJECTS?.trim()
  const maaEndWheel = process.env.AUTO_MAS_E2E_MAAEND_WHEEL?.trim()
  const okwwWheel = process.env.AUTO_MAS_E2E_OKWW_WHEEL?.trim()
  const baahWheel = process.env.AUTO_MAS_E2E_BAAH_WHEEL?.trim()
  const extraWheels = (process.env.AUTO_MAS_E2E_EXTRA_WHEELS ?? '')
    .split(path.delimiter)
    .filter(Boolean)
    .map(wheel => path.resolve(wheel))
  await runProfileSeed(dataRoot, 'seed-profile.py', pluginsOnly ? ['--plugins-only'] : [], {
    ...pythonEnv,
    AUTO_MAS_E2E_PLUGIN_PROJECTS: projects ? path.resolve(projects) : '',
    AUTO_MAS_E2E_MAAEND_WHEEL: maaEndWheel ? path.resolve(maaEndWheel) : '',
    AUTO_MAS_E2E_OKWW_WHEEL: okwwWheel ? path.resolve(okwwWheel) : '',
    AUTO_MAS_E2E_BAAH_WHEEL: baahWheel ? path.resolve(baahWheel) : '',
    AUTO_MAS_E2E_EXTRA_WHEELS: extraWheels.join(path.delimiter),
  })
}

export function parseLauncherArgs(argv, env = process.env) {
  return {
    inPlace: argv.includes('--in-place') || env.AUTO_MAS_E2E_IN_PLACE === '1',
    playwrightArgs: argv.filter(argument => argument !== '--in-place'),
  }
}

async function main() {
  const real = process.env.AUTO_MAS_E2E_REAL === '1'
  const { inPlace, playwrightArgs } = parseLauncherArgs(process.argv.slice(2))
  const keepRoot = process.env.AUTO_MAS_E2E_KEEP_ROOT === '1'
  const releaseRealRunLock = real ? await acquireRealRunLock() : undefined
  let dataRoot
  let runRoot
  try {
    await mkdir(tempBase, { recursive: true })
    runRoot = await mkdtemp(path.join(tempBase, 'auto-mas-e2e-'))
    const tempDirectory = path.join(runRoot, 'temp')
    await mkdir(tempDirectory, { recursive: true })
    let selected = {
      emulatorId: '',
      emulatorIndex: '',
      scriptType: '',
      scriptId: '',
      userId: '',
      accountName: '',
    }
    if (inPlace) {
      // 就地模式：直接用开发者自己调好的配置，方便顺手调试要接入的字段，跑完不清理
      dataRoot = path.resolve(process.env.AUTO_MAS_E2E_DATA_ROOT?.trim() || repositoryRoot)
      if (real) {
        // 就地真实运行同样要确认目标；不解析就会把空值传下去，让 spec 静默 skip 整条流程
        selected = await resolveRealTarget(dataRoot, process.env)
        console.warn(
          `[e2e] 真实 E2E 目标：${selected.accountName}（脚本 ${selected.scriptId} / 用户 ${selected.userId}）`
        )
      }
      console.warn(
        `[e2e] 就地数据根 ${dataRoot}：测试会写入它的 config/data/history/debug 且不清理`
      )
    } else {
      dataRoot = path.join(runRoot, 'data')
      if (real) {
        selected = await seedRealProfile(
          process.env.AUTO_MAS_E2E_TEMPLATE_ROOT ?? repositoryRoot,
          dataRoot,
          process.env
        )
        console.warn(
          `[e2e] 真实 E2E 目标：${selected.accountName}（脚本 ${selected.scriptId} / 用户 ${selected.userId}）`
        )
      }
      // 其他配置由隔离根按默认值新建，不复制本机工具、签到账号或启动队列。
      await mkdir(path.join(dataRoot, 'config'), { recursive: true })
      if (!real) {
        // 非真实流程使用有效的空公告缓存，避免当天线上维护把失败验证改成跳过。
        await writeFile(
          // 空数据根从 v1.11 初始化，交给正常升级流程生成 setting.yaml。
          path.join(dataRoot, 'config', 'Config.json'),
          JSON.stringify({
            Data: {
              Maintenance: JSON.stringify({ schema_version: 1, games: {} }),
              LastMaintenanceUpdated: new Date().toISOString(),
            },
          }),
          'utf8'
        )
      }
      console.warn(`[e2e] 隔离数据根 ${dataRoot}${keepRoot ? '（跑完保留）' : '（跑完删除）'}`)
    }
    const seedRealPlugins =
      real &&
      !inPlace &&
      (process.env.AUTO_MAS_E2E_PLUGIN_PROJECTS ||
        process.env.AUTO_MAS_E2E_MAAEND_WHEEL ||
        process.env.AUTO_MAS_E2E_BAAH_WHEEL ||
        process.env.AUTO_MAS_E2E_OKWW_WHEEL ||
        process.env.AUTO_MAS_E2E_EXTRA_WHEELS ||
        selected.scriptType === 'OkNteConfig')
    const pythonEnv = await prepareE2ePython(runRoot, {
      useInstalled: inPlace || (real && !seedRealPlugins),
    })
    await seedBrowserProfile(dataRoot, { real, inPlace, pythonEnv })
    if (seedRealPlugins) await seedPluginProfile(dataRoot, true, pythonEnv)
    // 真实模式以所选配置为准，清空未使用的模拟器变量，避免沿用上次运行的目标。
    const selectedEnv = Object.fromEntries(
      Object.entries({
        SCRIPT_ID: selected.scriptId,
        USER_ID: selected.userId,
        ACCOUNT_NAME: selected.accountName,
        EMULATOR_ID: selected.emulatorId,
        EMULATOR_INDEX: selected.emulatorIndex,
      })
        .filter(([, value]) => real || value)
        .map(([key, value]) => [`AUTO_MAS_E2E_${key}`, value])
    )
    const cli = path.join(path.dirname(require.resolve('@playwright/test/package.json')), 'cli.js')
    const child = spawn(process.execPath, [cli, 'test', ...playwrightArgs], {
      cwd: frontendRoot,
      stdio: 'inherit',
      windowsHide: true,
      env: {
        ...process.env,
        TEMP: tempDirectory,
        TMP: tempDirectory,
        TMPDIR: tempDirectory,
        AUTO_MAS_E2E_DATA_ROOT: dataRoot,
        ...pythonEnv,
        ...selectedEnv,
        AUTO_MAS_E2E_IN_PLACE: inPlace ? '1' : '',
        ...(real ? { PLAYWRIGHT_NO_COPY_PROMPT: '1' } : {}),
      },
    })
    process.exitCode = await waitForExit(child)
  } finally {
    try {
      if (runRoot) {
        assert(
          path.dirname(runRoot) === tempBase &&
            path.basename(runRoot).startsWith('auto-mas-e2e-') &&
            !isPathInside(frontendRoot, runRoot),
          '拒绝清理 E2E 临时目录之外的路径'
        )
        await rm(keepRoot ? path.join(runRoot, 'venv') : runRoot, {
          recursive: true,
          force: true,
          maxRetries: 10,
          retryDelay: 500,
        })
        if (keepRoot) console.warn(`[e2e] 已保留数据根：${dataRoot}`)
      }
    } finally {
      await releaseRealRunLock?.()
    }
  }
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  await main()
}
