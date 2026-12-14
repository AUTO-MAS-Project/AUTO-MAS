// 只使用当前检出的宿主源码，不依赖开发后端的端口和已启用插件。
import { execFileSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import { generate } from 'openapi-typescript-codegen'

const cwd = fileURLToPath(new URL('../../', import.meta.url))
function run(command, args) {
  return execFileSync(command, args, {
    cwd,
    encoding: 'utf8',
    stdio: 'pipe',
    maxBuffer: 32 * 1024 * 1024,
  })
}

const script = 'scripts/export_openapi.py'
function exportSchema() {
  if (!process.env.AUTO_MAS_DEV_ENV_ROOT) {
    return run('uv', ['run', '--no-sync', 'python', script])
  }

  const python = run('pwsh', [
    '-NoProfile',
    '-File',
    'scripts/dev-backend.ps1',
    'Check',
    '-Target',
    'Test',
    '-PythonPathOnly',
  ]).trim()
  return run(python, [script])
}

await generate({ input: JSON.parse(exportSchema()), output: './src/api', httpClient: 'axios' })
