/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { QueueConfig_CycleInput } from './QueueConfig_CycleInput';
import type { QueueConfig_InfoInput } from './QueueConfig_InfoInput';
import type { TimelineQueueItemWrite } from './TimelineQueueItemWrite';
import type { TimelineTimeSetWrite } from './TimelineTimeSetWrite';
/**
 * ``TimeSet``、``QueueItem`` 给出时按这个顺序替换整组，没列出来的删掉。
 */
export type TimelineQueuePayload = {
    Info?: (QueueConfig_InfoInput | null);
    Cycle?: (QueueConfig_CycleInput | null);
    /**
     * 整组定时
     */
    TimeSet?: (Array<TimelineTimeSetWrite> | null);
    /**
     * 整组队列项
     */
    QueueItem?: (Array<TimelineQueueItemWrite> | null);
};
