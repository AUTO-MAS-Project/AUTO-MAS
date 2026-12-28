/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { QueueItem_InfoInput } from './QueueItem_InfoInput';
import type { QueueItem_ScheduleInput } from './QueueItem_ScheduleInput';
export type TimelineQueueItemWrite = {
    Info?: (QueueItem_InfoInput | null);
    Schedule?: (QueueItem_ScheduleInput | null);
    /**
     * 队列项ID，空值表示新建
     */
    uid?: (string | null);
};
