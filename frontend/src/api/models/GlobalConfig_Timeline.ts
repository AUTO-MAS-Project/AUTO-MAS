/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { TimelineRow } from './TimelineRow';
export type GlobalConfig_Timeline = {
    /**
     * 是否启用调度时间轴页面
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
