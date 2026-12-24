/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { QueueConfig } from './QueueConfig';
import type { TimelineQueueItem } from './TimelineQueueItem';
import type { TimelineTimeSet } from './TimelineTimeSet';
export type TimelineQueue = {
    /**
     * 队列ID
     */
    queueId: string;
    /**
     * 在时间轴上建的；只跑一次的跑完后，单独一块的整条删掉，其余的留成手动
     */
    fromTimeline: boolean;
    /**
     * 队列配置
     */
    data: QueueConfig;
    /**
     * 定时，按顺序排列
     */
    timeSets: Array<TimelineTimeSet>;
    /**
     * 队列项，按执行顺序排列
     */
    items: Array<TimelineQueueItem>;
};
