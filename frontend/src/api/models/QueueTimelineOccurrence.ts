/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
export type QueueTimelineOccurrence = {
    /**
     * 队列ID
     */
    queueId: string;
    /**
     * 触发原因
     */
    reason: QueueTimelineOccurrence.reason;
    /**
     * 计划时刻, 带主机时区偏移
     */
    plannedAt: string;
    /**
     * 定时触发对应的时间设置ID
     */
    timeSetId?: (string | null);
    /**
     * 是否为估计值; 循环第二次起按间隔外推, 实际以每次受理时刻为准
     */
    estimated: boolean;
    /**
     * 按计划日期的星期不会执行的队列项ID
     */
    skippedQueueItemIds: Array<string>;
};
export namespace QueueTimelineOccurrence {
    /**
     * 触发原因
     */
    export enum reason {
        TIMED = 'timed',
        CYCLE = 'cycle',
    }
}

