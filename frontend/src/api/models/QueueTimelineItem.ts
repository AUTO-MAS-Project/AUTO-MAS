/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
export type QueueTimelineItem = {
    /**
     * 队列项ID
     */
    queueItemId: string;
    /**
     * 托管ID, 队列项未选择托管时为空
     */
    scriptId?: (string | null);
    /**
     * 托管显示名称, 未选择或已失效时为空字符串
     */
    name: string;
    /**
     * 该队列项允许执行的星期
     */
    days: Array<string>;
};

