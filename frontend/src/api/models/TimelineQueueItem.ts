/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { QueueItem } from './QueueItem';
export type TimelineQueueItem = {
    /**
     * 队列项ID
     */
    uid: string;
    /**
     * 队列项配置
     */
    data: QueueItem;
    /**
     * 占哪一行，空值表示没有地方跑
     */
    lane: (string | null);
};
