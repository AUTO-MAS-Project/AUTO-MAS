/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
export type ConfigUpdateOut = {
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
     * 本次实际受理的 group.field 与后台任务 UUID
     */
    triggerTasks?: Record<string, string>;
    reason?: (string | null);
    /**
     * 按 group.field 定位的校验错误
     */
    fieldErrors?: Record<string, string>;
};
