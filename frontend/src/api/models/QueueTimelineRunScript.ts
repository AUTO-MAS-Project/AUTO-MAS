/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { QueueTimelineRunUser } from './QueueTimelineRunUser';
export type QueueTimelineRunScript = {
    /**
     * 运行树中的托管节点ID
     */
    spanId: string;
    /**
     * 托管ID
     */
    scriptId?: (string | null);
    /**
     * 托管名称
     */
    name: string;
    /**
     * 开始时刻
     */
    startedAt: string;
    /**
     * 结束时刻, 运行中为空
     */
    endedAt?: (string | null);
    /**
     * 同账号状态
     */
    status: string;
    /**
     * 账号区间, 按开始时刻
     */
    users: Array<QueueTimelineRunUser>;
};

