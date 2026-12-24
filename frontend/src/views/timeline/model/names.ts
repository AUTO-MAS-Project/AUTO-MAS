/** 脚本文件显示成不带目录、不带扩展名的文件名。 */
export function fileName(path: string): string {
  const base = path.split(/[\\/]/).pop() ?? path
  return base.replace(/\.[^.]+$/, '') || base
}
