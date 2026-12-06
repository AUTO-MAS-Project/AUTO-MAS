/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { PluginInstallation } from './PluginInstallation';
export type PluginInstallationOut = {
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
    rejectReason?: (string | null);
    data?: (PluginInstallation | null);
    ready?: boolean;
};

