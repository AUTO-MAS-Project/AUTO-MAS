/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { TimelineLane } from './TimelineLane';
import type { TimelineQueue } from './TimelineQueue';
import type { TimelineScript } from './TimelineScript';
export type TimelineBoardOut = {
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
    uiSources?: Array<string>;
    /**
     * 要显示的行，按显示顺序
     */
    lanes?: Array<TimelineLane>;
    /**
     * 还能加的行
     */
    addableLanes?: Array<TimelineLane>;
    /**
     * 全部托管
     */
    scripts?: Array<TimelineScript>;
    /**
     * 全部队列
     */
    queues?: Array<TimelineQueue>;
    /**
     * 脚本文件近几次用时的中位数，整分钟，键是路径
     */
    fileEstimates?: Record<string, number>;
    /**
     * 时间轴收着
     */
    collapsed?: boolean;
    /**
     * 睡着以后定时能叫醒电脑
     */
    wakeEnabled?: boolean;
};
