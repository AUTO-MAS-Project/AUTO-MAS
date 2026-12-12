/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { MissingPluginOut } from './MissingPluginOut';
/**
 * 业务初始化失败的结算阶段；字段均有长度上限，整体远低于 64 KiB。
 */
export type BusinessFailureOut = {
    /**
     * 失败阶段：插件加载、配置迁移或业务启动
     */
    stage: BusinessFailureOut.stage;
    /**
     * 错误码，如 BUSINESS_REQUIRED_PLUGIN_MISSING
     */
    code: string;
    /**
     * 截断后的失败摘要
     */
    message: string;
    /**
     * 当前受管操作编号，非受管启动为空
     */
    operationId?: (string | null);
    /**
     * 没能就绪的必需插件，最多 16 项
     */
    missingPlugins?: Array<MissingPluginOut>;
    /**
     * 超出上限未列出的项数
     */
    missingPluginsOmitted?: number;
};
export namespace BusinessFailureOut {
    /**
     * 失败阶段：插件加载、配置迁移或业务启动
     */
    export enum stage {
        PLUGIN_LOAD = 'plugin_load',
        CONFIG_MIGRATION = 'config_migration',
        BUSINESS_START = 'business_start',
    }
}

