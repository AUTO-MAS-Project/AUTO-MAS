import type { FileRole, TimelineItem } from './types'

/**
 * 脚本文件存成队列的运行前、运行后脚本：粘在头上的是运行前，粘在尾上的是运行后；
 * 单独一块、夹在两个托管中间的，是没有任务、只有运行前脚本的队列。
 */

/** 它不占桌面也不占模拟器，总画在第一条后台行。 */
export const FILE_LANE = 'bg:1'

/** 它没有 QueueItem 可以当 id，跟着队列走。 */
export const fileItemId = (queueId: string, role: FileRole): string => `${queueId}/${role}`

export const isFile = (item: Pick<TimelineItem, 'file'>): boolean => item.file !== null

/** 代表整条的那一块：第一个托管，没有托管的是脚本文件。队列叫什么、拖谁带着整条走，都看它。 */
export const leadOf = (items: readonly TimelineItem[]): TimelineItem | undefined =>
  items.find(item => !isFile(item)) ?? items[0]
