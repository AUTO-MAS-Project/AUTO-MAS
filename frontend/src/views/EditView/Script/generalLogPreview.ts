export async function readGeneralLogPreview(
  scriptId: string,
  logPath: string,
  logPathFormat: string
): Promise<string> {
  if (!logPathFormat || (await window.electronAPI.fileExists(logPath))) {
    return window.electronAPI.readFile(logPath)
  }
  const resolved = await window.electronAPI.resolveGeneralLogPreview(
    scriptId,
    logPath,
    logPathFormat
  )
  return window.electronAPI.readFile(resolved)
}
