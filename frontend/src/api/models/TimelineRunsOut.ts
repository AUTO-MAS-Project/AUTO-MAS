/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { RunRecord } from './RunRecord';
export type TimelineRunsOut = {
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
     * 和这段时间有重叠的，按先后排列；任务还在跑的不算
     */
    runs?: Array<RunRecord>;
};
