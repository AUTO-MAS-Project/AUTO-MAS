/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { QueueTimelineMissed } from './QueueTimelineMissed';
import type { QueueTimelineOccurrence } from './QueueTimelineOccurrence';
import type { QueueTimelineOffset } from './QueueTimelineOffset';
import type { QueueTimelineQueue } from './QueueTimelineQueue';
import type { QueueTimelineRun } from './QueueTimelineRun';
import type { QueueTimelineSpan } from './QueueTimelineSpan';
export type QueueTimelineOut = {
    /**
     * 状态码
     */
    code?: number;
    /**
     * 操作状态
     */
    status?: string;
    /**
     * 操作消息
     */
    message?: string;
    /**
     * 主机当前时刻, 带主机时区偏移
     */
    now: string;
    /**
     * 主机当前相对 UTC 的偏移分钟数
     */
    hostUtcOffsetMinutes: number;
    /**
     * 开发后端是否暂停了启动、定时和循环自动运行
     */
    automationPaused?: boolean;
    /**
     * 是否有循环队列因展开次数上限被截断
     */
    truncated?: boolean;
    /**
     * 队列, 按队列顺序
     */
    queues: Array<QueueTimelineQueue>;
    /**
     * 区间内有交叠的实际运行, 含进行中的
     */
    runs?: Array<QueueTimelineRun>;
    /**
     * 区间内的计划触发, 按计划时刻排序
     */
    occurrences: Array<QueueTimelineOccurrence>;
    /**
     * 区间内计划了但定时器没有派发的触发
     */
    missed?: Array<QueueTimelineMissed>;
    /**
     * 区间内后端在线的时段, 按开始时刻
     */
    uptime?: Array<QueueTimelineSpan>;
    /**
     * 开始记录实际运行的时刻; 之前的计划没有实际数据
     */
    recordingSince?: (string | null);
    /**
     * 查询区间前后各一天内主机时区偏移的变化, 按时刻排序; 用于夏令时前后排位置
     */
    hostOffsets?: Array<QueueTimelineOffset>;
};

