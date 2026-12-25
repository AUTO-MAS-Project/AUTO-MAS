// 前端架构边界与契约一致性检查（随 yarn typecheck 与 CI 运行）：
// 1. 顶层目录白名单（防旧路径 views/、components/、host/ 回流）
// 2. 严格单向层依赖（shared < platform < plugin-host < modules < app）
// 3. 任何 */internal/* 文件禁止被父目录之外导入（消灭假 internal/）
// 4. 跨业务模块只能走 public / public/<file>，禁止循环依赖
// 5. @auto-mas/{ui,blocks,controls} 运行时导出与 docs/plugin/panel-sdk.d.ts 1:1 一致
import { readFileSync, readdirSync } from 'node:fs'
import { posix as path } from 'node:path'
import { fileURLToPath } from 'node:url'
import ts from 'typescript'
import { parse } from 'vue/compiler-sfc'

const src = fileURLToPath(new URL('../src/', import.meta.url))
const allowedLayers = new Set(['api', 'app', 'shared', 'platform', 'plugin-host', 'modules'])
const dependencies = new Map()
const errors = new Set()

function checkInternalBoundary(fromFile, target) {
  const parts = target.split('/')
  const internalIdx = parts.indexOf('internal')
  if (internalIdx <= 0) return
  const ownerPrefix = parts.slice(0, internalIdx).join('/') + '/'
  if (!fromFile.startsWith(ownerPrefix)) {
    errors.add(`${fromFile} → ${target} 越权导入内部目录 internal/`)
  }
}

for (const raw of readdirSync(src, { recursive: true })) {
  const file = raw.replaceAll('\\', '/')
  if (!/\.(vue|tsx?)$/.test(file) || /\.(test|spec)\.tsx?$/.test(file)) continue
  const parts = file.split('/')
  const [layer, owner] = parts
  if (parts.length > 1 && !allowedLayers.has(layer)) {
    errors.add(`${file} 位于未允许的顶层目录 ${layer}/`)
    continue
  }
  if (!['shared', 'platform', 'plugin-host', 'modules'].includes(layer)) continue

  let code = readFileSync(src + file, 'utf8')
  if (file.endsWith('.vue')) {
    const { script, scriptSetup } = parse(code, { filename: file }).descriptor
    code = [script?.content, scriptSetup?.content].join('\n')
  }
  for (const { fileName } of ts.preProcessFile(code, true, true).importedFiles) {
    if (!/^(?:@\/|\/src\/|\.\.?\/)/.test(fileName)) continue
    const absolute = path.resolve('/src', path.dirname(file), fileName.replace(/^@\//, '/src/'))
    const target = path.relative('/src', absolute).split('?')[0]
    const [to, other] = target.split('/')
    const edge = `${file} → ${target}`

    checkInternalBoundary(file, target)

    if (layer === 'shared') {
      if (to !== 'shared') errors.add(edge)
      continue
    }
    if (target.startsWith('../electron/')) continue
    if (layer === 'platform') {
      if (!['platform', 'shared', 'api'].includes(to)) errors.add(edge)
      continue
    }
    if (layer === 'plugin-host') {
      if (!['plugin-host', 'platform', 'shared', 'api'].includes(to)) errors.add(edge)
      continue
    }
    // layer === 'modules'
    if (['plugin-host', 'platform', 'shared', 'api'].includes(to)) continue
    if (to !== 'modules') {
      errors.add(edge)
      continue
    }
    if (other === owner) continue
    const entry = target
      .slice('modules/'.length)
      .replace(/\.tsx?$/, '')
      .replace(/\/index$/, '')
    if (!/^[^/]+\/public(?:\/[^/]+)?$/.test(entry)) errors.add(`${edge} 不是公开入口`)
    if (!dependencies.has(owner)) dependencies.set(owner, new Set())
    dependencies.get(owner).add(other)
  }
}

const done = new Set()
function visit(name, stack) {
  if (done.has(name)) return
  if (stack.includes(name)) {
    errors.add('模块循环依赖 ' + [...stack, name].join(' → '))
    return
  }
  for (const next of dependencies.get(name) ?? []) visit(next, [...stack, name])
  done.add(name)
}
for (const name of dependencies.keys()) visit(name, [])

function collectRuntimeValueExports(relPath) {
  const source = readFileSync(fileURLToPath(new URL(`../${relPath}`, import.meta.url)), 'utf8')
  const sf = ts.createSourceFile(relPath, source, ts.ScriptTarget.Latest, true)
  const names = new Set()
  for (const stmt of sf.statements) {
    if (ts.isExportDeclaration(stmt) && !stmt.isTypeOnly && stmt.exportClause && ts.isNamedExports(stmt.exportClause)) {
      for (const el of stmt.exportClause.elements) {
        if (!el.isTypeOnly) names.add(el.name.text)
      }
      continue
    }
    const isExported = stmt.modifiers?.some(m => m.kind === ts.SyntaxKind.ExportKeyword)
    if (!isExported) continue
    if ((ts.isFunctionDeclaration(stmt) || ts.isClassDeclaration(stmt)) && stmt.name) {
      names.add(stmt.name.text)
    } else if (ts.isVariableStatement(stmt)) {
      for (const decl of stmt.declarationList.declarations) {
        if (ts.isIdentifier(decl.name)) names.add(decl.name.text)
      }
    }
  }
  return names
}

function collectSdkModuleExports(sf, moduleName) {
  const names = new Set()
  let found = false
  for (const stmt of sf.statements) {
    if (!ts.isModuleDeclaration(stmt) || stmt.name.text !== moduleName || !stmt.body || !ts.isModuleBlock(stmt.body)) {
      continue
    }
    found = true
    for (const item of stmt.body.statements) {
      const isExported = item.modifiers?.some(m => m.kind === ts.SyntaxKind.ExportKeyword)
      if (!isExported) continue
      if ((ts.isFunctionDeclaration(item) || ts.isClassDeclaration(item)) && item.name) {
        names.add(item.name.text)
      } else if (ts.isVariableStatement(item)) {
        for (const decl of item.declarationList.declarations) {
          if (ts.isIdentifier(decl.name)) names.add(decl.name.text)
        }
      }
    }
  }
  return found ? names : null
}

const sdkPath = fileURLToPath(new URL('../../docs/plugin/panel-sdk.d.ts', import.meta.url))
const sdkSource = readFileSync(sdkPath, 'utf8')
const sdkSf = ts.createSourceFile('panel-sdk.d.ts', sdkSource, ts.ScriptTarget.Latest, true)
for (const [moduleName, entryFile] of [
  ['@auto-mas/ui', 'src/shared/ui/index.ts'],
  ['@auto-mas/blocks', 'src/plugin-host/blocks/index.ts'],
  ['@auto-mas/controls', 'src/plugin-host/pluginControls.ts'],
]) {
  const runtimeExports = collectRuntimeValueExports(entryFile)
  const sdkExports = collectSdkModuleExports(sdkSf, moduleName)
  if (!sdkExports) {
    errors.add(`panel-sdk.d.ts 缺少模块声明 ${moduleName}`)
    continue
  }
  for (const name of runtimeExports) {
    if (!sdkExports.has(name)) errors.add(`${moduleName} 运行时导出 ${name}（${entryFile}）未在 docs/plugin/panel-sdk.d.ts 声明`)
  }
  for (const name of sdkExports) {
    if (!runtimeExports.has(name)) errors.add(`${moduleName} 在 docs/plugin/panel-sdk.d.ts 声明了 ${name}，但 ${entryFile} 未导出`)
  }
}

// 校验 PluginPanelContext 字段集合：contract.ts 四组能力并集 ↔ docs/plugin/panel-sdk.d.ts 声明完全一致
function collectInterfaceMembers(sf, moduleName, interfaceNames) {
  const members = new Set()
  const scan = statements => {
    for (const stmt of statements) {
      if (ts.isInterfaceDeclaration(stmt) && interfaceNames.has(stmt.name.text)) {
        for (const m of stmt.members) {
          if (m.name && ts.isIdentifier(m.name)) members.add(m.name.text)
        }
      }
    }
  }
  if (!moduleName) {
    scan(sf.statements)
    return members
  }
  for (const stmt of sf.statements) {
    if (ts.isModuleDeclaration(stmt) && stmt.name.text === moduleName && stmt.body && ts.isModuleBlock(stmt.body)) {
      scan(stmt.body.statements)
    }
  }
  return members
}

const contractPath = fileURLToPath(new URL('../src/plugin-host/contract.ts', import.meta.url))
const contractSf = ts.createSourceFile('contract.ts', readFileSync(contractPath, 'utf8'), ts.ScriptTarget.Latest, true)
const runtimePanelMembers = collectInterfaceMembers(
  contractSf,
  null,
  new Set(['PanelCoreContext', 'PanelSaveCapability', 'ScriptEditorCapability', 'ToolCapability'])
)
const sdkPanelMembers = collectInterfaceMembers(sdkSf, '@auto-mas/host', new Set(['PluginPanelContext']))
for (const name of runtimePanelMembers) {
  if (!sdkPanelMembers.has(name)) errors.add(`PluginPanelContext 运行时字段 ${name}（contract.ts）未在 docs/plugin/panel-sdk.d.ts 声明`)
}
for (const name of sdkPanelMembers) {
  if (!runtimePanelMembers.has(name)) errors.add(`PluginPanelContext 在 docs/plugin/panel-sdk.d.ts 声明了 ${name}，但 contract.ts 未定义`)
}

if (errors.size) {
  console.error('前端依赖越界\n' + [...errors].join('\n'))
  process.exitCode = 1
}
