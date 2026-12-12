/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
export type QueueTimelineRunUser = {
    /**
     * 运行树中的账号节点ID
     */
    spanId: string;
    /**
     * 账号ID
     */
    userId?: (string | null);
    /**
     * 账号名称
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
     * running / success / partial / failed / skipped / cancelled / interrupted / other
     */
    status: string;
};

