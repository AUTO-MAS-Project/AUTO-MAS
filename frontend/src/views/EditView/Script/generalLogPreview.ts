import { GetService } from '@/api'

export async function readGeneralLogPreview(
  scriptId: string,
  logPath: string,
  logPathFormat: string
): Promise<string> {
  if (!logPathFormat || (await window.electronAPI.fileExists(logPath))) {
    return window.electronAPI.readFile(logPath)
  }
  const result = await GetService.generalLogPreviewApiScriptsGeneralLogPreviewPost({
    scriptId,
    logPath,
    logPathFormat,
  })
  if (result.code !== 200 || !result.path) throw new Error(result.message)
  return window.electronAPI.readFile(result.path)
}
