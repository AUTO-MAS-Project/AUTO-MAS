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
