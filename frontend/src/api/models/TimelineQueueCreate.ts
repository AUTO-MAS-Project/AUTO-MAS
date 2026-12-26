/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { TimelineQueuePayload } from './TimelineQueuePayload';
export type TimelineQueueCreate = {
    op: 'create';
    /**
     * 调用方给的记号，用来认领新建的 ID
     */
    ref: string;
    /**
     * 排在哪条队列前面，空值或者那条已经不在时排最后
     */
    before?: (string | null);
    /**
     * 接在同一批里新建的哪条队列后面，写它的 ref
     */
    followRef?: (string | null);
    /**
     * 撤销移除旧页面建的队列时写 false，它不算时间轴建的
     */
    fromTimeline?: boolean;
    queue: TimelineQueuePayload;
};
