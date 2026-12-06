/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { QueueTimelineItem } from './QueueTimelineItem';
export type QueueTimelineQueue = {
    /**
     * 队列ID
     */
    queueId: string;
    /**
     * 队列名称
     */
    name: string;
    /**
     * 是否启用定时启动
     */
    timeEnabled: boolean;
    /**
     * 是否启用循环运行
     */
    cycleEnabled: boolean;
    /**
     * 循环间隔, 单位分钟
     */
    cycleIntervalMinutes: number;
    /**
     * 启动时运行模式
     */
    startupMode: QueueTimelineQueue.startupMode;
    /**
     * 下次启动 AUTO-MAS 时是否会按启动时运行触发该队列
     */
    startupWillRun: boolean;
    /**
     * 队列项, 按队列顺序
     */
    items: Array<QueueTimelineItem>;
    /**
     * 已启用的定时数; 队列关闭定时启动时仍照实统计
     */
    timeSetCount?: number;
    /**
     * 最近几次完整运行耗时的中位数, 单位秒; 无记录时为空
     */
    estimatedSeconds?: (number | null);
    /**
     * 估计耗时用到的运行次数
     */
    estimateSamples?: number;
};
export namespace QueueTimelineQueue {
    /**
     * 启动时运行模式
     */
    export enum startupMode {
        NEVER = 'Never',
        ALWAYS = 'Always',
        DAILY_FIRST = 'DailyFirst',
    }
}

