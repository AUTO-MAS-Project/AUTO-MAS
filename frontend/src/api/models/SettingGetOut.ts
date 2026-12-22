/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { GlobalConfig } from './GlobalConfig';
export type SettingGetOut = {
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
    uiSources?: Array<string>;
    /**
     * 全局设置数据
     */
    data: GlobalConfig;
    /**
     * macOS 桌面登录项的系统状态；其他平台为空
     */
    macosLoginItemStatus?: ('enabled' | 'not-registered' | 'requires-approval' | 'not-found' | 'unavailable' | null);
    /**
     * 当前平台支持注册定时唤醒
     */
    scheduledWakeupSupported?: boolean;
};
