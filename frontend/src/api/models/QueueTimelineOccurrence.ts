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
     * 计划时刻, 带主机时区偏移; 只用来排位置: 春季跳钟时不存在的定时班次 取跳钟那一刻, 秋季回拨重复的时刻取第一次
     */
    plannedAt: string;
    /**
     * 定时班次的主机本地墙钟日期与时刻 (YYYY-MM-DDTHH:MM:SS, 不带偏移), 与运行、没触发记录对账时用它; 循环为空
     */
    plannedWall?: (string | null);
    /**
     * 定时触发对应的时间设置ID
     */
    timeSetId?: (string | null);
    /**
     * 是否为估计值; 循环第二次起按间隔外推, 实际以每次受理时刻为准
     */
    estimated: boolean;
    /**
     * 按计划日期的星期不会执行的队列项ID, 按现在的设置算; 按当时的配置或记录补回的过去定时不知道当时的设置, 为空
     */
    skippedQueueItemIds: Array<string>;
    /**
     * 已过去的定时: 当时生效的定时配置里也有这一班为 true, 没有为 false (按现在的配置推算出来的), 没有当时的配置记录或不是过去的定时为空; 现在的配置已不再展开、按当时的配置或记录补回的计划也为 true
     */
    scheduledThen?: (boolean | null);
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
