// 宿主层不能依赖页面。业务模块间通过 public 入口访问，避免为一个函数加载整页组件。
import { readFileSync, readdirSync } from 'node:fs'
import { posix as path } from 'node:path'
import { fileURLToPath } from 'node:url'
import ts from 'typescript'
import { parse } from 'vue/compiler-sfc'

const src = fileURLToPath(new URL('../src/', import.meta.url))
const allowedLayers = new Set(['api', 'app', 'shared', 'host', 'modules'])
const dependencies = new Map()
const errors = new Set()
for (const raw of readdirSync(src, { recursive: true })) {
  const file = raw.replaceAll('\\', '/')
  if (!/\.(vue|tsx?)$/.test(file) || /\.(test|spec)\.tsx?$/.test(file)) continue
  const parts = file.split('/')
  const [layer, owner] = parts
  // 顶层未知目录（如合入旧路径的 views/、components/）直接报错，避免静默绕过检查。
  if (parts.length > 1 && !allowedLayers.has(layer)) {
    errors.add(file + ' 位于未允许的顶层目录 ' + layer + '/')
    continue
  }
  if (!['shared', 'host', 'modules'].includes(layer)) continue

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
    const edge = file + ' → ' + target
    if (layer === 'shared' && to !== 'shared') errors.add(edge)
    if (layer === 'shared') continue
    if (target.startsWith('../electron/') || ['host', 'shared', 'api'].includes(to)) continue
    if (layer !== 'modules' || to !== 'modules') {
      errors.add(edge)
      continue
    }
    if (other === owner) continue
    const entry = target
      .slice('modules/'.length)
      .replace(/\.tsx?$/, '')
      .replace(/\/index$/, '')
    if (!/^[^/]+\/public(?:\/[^/]+)?$/.test(entry)) errors.add(edge + ' 不是公开入口')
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

// 校验插件公开包运行时导出与 docs/plugin/panel-sdk.d.ts 的声明集合 1:1 一致，防止契约静默漂移。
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
    if (
      (ts.isFunctionDeclaration(stmt) || ts.isClassDeclaration(stmt)) &&
      stmt.name
    ) {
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
      if (
        (ts.isFunctionDeclaration(item) || ts.isClassDeclaration(item)) &&
        item.name
      ) {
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
  ['@auto-mas/blocks', 'src/host/blocks/index.ts'],
  ['@auto-mas/controls', 'src/host/pluginControls.ts'],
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

if (errors.size) {
  console.error('前端依赖越界\n' + [...errors].join('\n'))
  process.exitCode = 1
}
