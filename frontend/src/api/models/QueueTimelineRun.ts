/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { QueueTimelineRunScript } from './QueueTimelineRunScript';
export type QueueTimelineRun = {
    /**
     * 任务ID
     */
    taskId: string;
    /**
     * 队列ID, 单独运行托管时为空
     */
    queueId?: (string | null);
    /**
     * manual / startup / timed / cycle
     */
    trigger: string;
    /**
     * 定时触发对应的计划时刻
     */
    plannedAt?: (string | null);
    /**
     * 定时触发对应班次的主机本地墙钟, 同计划的 plannedWall
     */
    plannedWall?: (string | null);
    /**
     * 受理时刻
     */
    startedAt: string;
    /**
     * 结束时刻, 运行中为空
     */
    endedAt?: (string | null);
    /**
     * running / success / failed / cancelled / interrupted / other
     */
    status: string;
    /**
     * 托管区间, 按开始时刻
     */
    scripts: Array<QueueTimelineRunScript>;
};
