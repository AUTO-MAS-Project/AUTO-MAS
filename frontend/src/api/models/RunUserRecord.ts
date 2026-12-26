/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
export type RunUserRecord = {
    /**
     * 账号 ID
     */
    id: string;
    /**
     * 账号名
     */
    name: string;
    /**
     * 账号状态，和运行树里的一样
     */
    status: string;
    /**
     * 开跑时刻
     */
    startedAt?: (string | null);
    /**
     * 结束时刻
     */
    endedAt?: (string | null);
};
