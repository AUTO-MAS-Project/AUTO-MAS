/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { TimelineQueuePayload } from './TimelineQueuePayload';
export type TimelineQueueUpdate = {
    op: 'update';
    /**
     * 队列ID
     */
    queueId: string;
    /**
     * 接在同一批里新建的哪条队列后面，写它的 ref
     */
    followRef?: (string | null);
    queue: TimelineQueuePayload;
};
