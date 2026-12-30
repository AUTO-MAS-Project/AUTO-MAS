export function pathFilters(name: string, extensions?: string[] | null) {
  if (!extensions?.length) return undefined
  // macOS 原生程序可以没有扩展名。配置文件等选择器仍遵循面板声明。
  if (window.electronAPI?.isMacOS && extensions.some(ext => /^(exe|bat|cmd)$/i.test(ext)))
    return undefined
  // Vue 响应式数组不能直接通过 Electron IPC 的结构化克隆。
  return [{ name, extensions: [...extensions] }]
}

export function executableFilters(t: (key: string) => string, extensions: string[]) {
  return [
    ...(pathFilters(t('core.edit.executables'), extensions) ?? []),
    { name: t('core.edit.allFiles'), extensions: ['*'] },
  ]
}

export function scriptFileFilters(t: (key: string) => string) {
  const allFiles = { name: t('core.comp.allFiles'), extensions: ['*'] }
  if (window.electronAPI?.isMacOS) {
    return [
      allFiles,
      { name: t('core.comp.scriptFiles'), extensions: ['py', 'sh', 'zsh', 'js', 'ps1'] },
    ]
  }
  return [
    { name: t('core.comp.executables'), extensions: ['exe', 'bat', 'cmd', 'ps1'] },
    { name: t('core.comp.scriptFiles'), extensions: ['py', 'js', 'sh'] },
    allFiles,
  ]
}
