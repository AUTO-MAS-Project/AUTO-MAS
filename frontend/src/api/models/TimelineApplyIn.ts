/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { TimelineWrite } from './TimelineWrite';
export type TimelineApplyIn = {
    /**
     * 按顺序写，全部成功才落盘
     */
    writes: Array<TimelineWrite>;
};
