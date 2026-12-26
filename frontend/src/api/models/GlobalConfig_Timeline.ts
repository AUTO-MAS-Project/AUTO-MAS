/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { TimelineRow } from './TimelineRow';
export type GlobalConfig_Timeline = {
    /**
     * 调度队列是否用时间轴界面；用着时，定时和循环撞上同一个桌面的才排队
     */
    Enabled?: (boolean | null);
    /**
     * 时间轴是否收起
     */
    Collapsed?: (boolean | null);
    /**
     * 时间轴的行，按显示顺序排列
     */
    Rows?: (Array<TimelineRow> | null);
};
