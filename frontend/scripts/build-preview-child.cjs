const { execFileSync } = require('node:child_process')
const { mkdirSync } = require('node:fs')
const { join } = require('node:path')

// Only Windows x64 ships the local multi-user RDP runtime.
if (process.platform === 'win32' && process.arch === 'x64') {
  const root = join(__dirname, '..')
  mkdirSync(join(root, 'dist-electron'), { recursive: true })
  execFileSync(
    process.env.CC || 'gcc',
    [
      '-m64',
      '-std=gnu11',
      '-O2',
      '-Wall',
      '-Wextra',
      '-Werror',
      '-shared',
      '-static-libgcc',
      '-I',
      process.env.NODE_API_INCLUDE || join(root, 'node_modules/node-api-headers/include'),
      'native/preview/child.c',
      '-o',
      'dist-electron/preview-child.node',
      '-luser32',
    ],
    { cwd: root, stdio: 'inherit', windowsHide: true }
  )
}
