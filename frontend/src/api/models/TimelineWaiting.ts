/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { TimelinePick } from './TimelinePick';
export type TimelineWaiting = {
    /**
     * 取消时用的 ID
     */
    waitingId: string;
    /**
     * 定时、循环、紧接在别的后面、手动点的
     */
    kind: TimelineWaiting.kind;
    /**
     * 队列 ID，直接跑托管时为空
     */
    queueId: (string | null);
    /**
     * 只跑哪几项，空的是整条
     */
    picks: Array<TimelinePick>;
    /**
     * 按几点排的先后
     */
    plannedAt: string;
};
export namespace TimelineWaiting {
    /**
     * 定时、循环、紧接在别的后面、手动点的
     */
    export enum kind {
        TIMED = 'timed',
        CYCLE = 'cycle',
        FOLLOW = 'follow',
        MANUAL = 'manual',
    }
}
