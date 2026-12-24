/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { TimelineLiveTask } from './TimelineLiveTask';
import type { TimelineWaiting } from './TimelineWaiting';
export type TimelineLiveOut = {
    /**
     * 状态码
     */
    code?: number;
    /**
     * 操作状态
     */
    status?: string;
    /**
     * 操作消息
     */
    message?: string;
    /**
     * 正在跑的任务，按受理先后
     */
    tasks?: Array<TimelineLiveTask>;
    /**
     * 到了点、在等同一个桌面上前一个跑完的队列，按先后
     */
    waiting?: Array<TimelineWaiting>;
};
