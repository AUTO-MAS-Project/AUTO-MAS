import { randomUUID } from 'node:crypto'
import { lstatSync } from 'node:fs'
import { join } from 'node:path'
import type { RuntimeClient } from './client'

const bootSessionId = randomUUID()
const writers = new Map<
  string,
  {
    writerPid: number
    writerStartedAt: string
    writerAppVersion: string
    bootSessionId: string
    parentPid: number
    parentProcessName: string | null
  }
>()

function assertInstallationIdle(root: string) {
  if (lstatSync(join(root, '.auto-mas-installing'), { throwIfNoEntry: false }))
    throw new Error('安装未完成，已停止写入启动记录')
}

/** Runtime 在发出 locked 前同时取得安装目录共享锁和操作独占锁，租约失效即撤销写权限。 */
export async function acquireOperationWriter(
  client: RuntimeClient,
  root: string,
  version: string,
  onLost: () => void
) {
  assertInstallationIdle(root)
  let lost = false
  const writer = {
    writerPid: process.pid,
    writerStartedAt: new Date(performance.timeOrigin).toISOString(),
    writerAppVersion: version.startsWith('v') ? version : 'v' + version,
    bootSessionId,
    parentPid: process.ppid,
    parentProcessName: null as string | null,
  }
  const revoke = () => {
    if (writers.get(root) === writer) writers.delete(root)
  }
  const release = await client.acquireOperationLock(
    () => {
      lost = true
      revoke()
      onLost()
    },
    details => {
      if (details.writerPid !== process.pid) return
      if (
        typeof details.writerStartedAt === 'string' &&
        Number.isFinite(Date.parse(details.writerStartedAt))
      )
        writer.writerStartedAt = details.writerStartedAt
      if (details.parentPid === process.ppid && typeof details.parentProcessName === 'string')
        writer.parentProcessName = details.parentProcessName
    }
  )
  try {
    assertInstallationIdle(root)
    if (lost || writers.has(root)) throw new Error('未取得独占操作锁')
    // 已落盘独立更新器的安装必须配套声明双锁的 Runtime。旧安装仍能通过原有路径完成迁移。
    if (
      !release.installGuard &&
      lstatSync(join(root, 'updater/auto-mas-updater.exe'), { throwIfNoEntry: false })
    )
      throw new Error('当前 Runtime 无法与独立更新器互斥，请用最新完整安装包修复')
    writers.set(root, writer)
  } catch (error) {
    await release()
    throw error
  }
  return Object.assign(
    async () => {
      revoke()
      await release()
    },
    { installGuard: release.installGuard }
  )
}

export function currentWriter(root: string, initiator: string) {
  assertInstallationIdle(root)
  const writer = writers.get(root)
  if (!writer) throw new Error('未持有操作锁，已停止写入启动记录')
  return { initiator, ...writer }
}
