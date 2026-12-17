/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { BAAHUserConfig } from './BAAHUserConfig';
import type { GeneralUserConfig } from './GeneralUserConfig';
import type { MaaEndUserConfig } from './MaaEndUserConfig';
import type { OkNteUserConfig } from './OkNteUserConfig';
import type { UserEntry } from './UserEntry';
export type UserCreateOut = {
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
     * 账号ID
     */
    userId: string;
    /**
     * 账号配置数据
     */
    data: (GeneralUserConfig | OkNteUserConfig | MaaEndUserConfig | BAAHUserConfig | UserEntry);
};
