/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { TimelineCreated } from './TimelineCreated';
export type TimelineApplyOut = {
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
     * 新建的队列，键是写入里的 ref
     */
    created?: Record<string, TimelineCreated>;
};
