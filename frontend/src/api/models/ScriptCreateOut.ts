/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { BAAHConfig } from './BAAHConfig';
import type { GeneralConfig } from './GeneralConfig';
import type { MaaEndConfig } from './MaaEndConfig';
import type { OkNteConfig } from './OkNteConfig';
import type { ScriptEntry } from './ScriptEntry';
export type ScriptCreateOut = {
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
     * 新创建的托管ID
     */
    scriptId: string;
    /**
     * 托管配置数据
     */
    data: (GeneralConfig | OkNteConfig | MaaEndConfig | BAAHConfig | ScriptEntry);
};
