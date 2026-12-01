/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
export type DispatchIn = {
    /**
     * 原生配置会话的停止操作
     */
    nativeConfigAction?: ('save' | 'close' | 'timeout' | null);
    /**
     * 目标任务ID, 设置类任务可选对应托管ID或账号ID, 代理类任务可选对应队列ID或托管ID
     */
    taskId: string;
};

