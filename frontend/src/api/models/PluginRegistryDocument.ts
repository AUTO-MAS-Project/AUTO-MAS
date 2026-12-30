/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { PluginFrontendInfo } from './PluginFrontendInfo';
import type { PluginProvidedScriptType } from './PluginProvidedScriptType';
import type { PluginRecord_info } from './PluginRecord_info';
import type { PluginRecord_ui } from './PluginRecord_ui';
/**
 * 沿用配置字段投影，并显式保留命令目标身份及运行时 UI 属性。
 */
export type PluginRegistryDocument = {
    ui?: (PluginRecord_ui | null);
    /**
     * 插件注册表项
     */
    info?: (PluginRecord_info | null);
    uid: string;
    /**
     * 已安装插件的 PNG 头像
     */
    iconPng?: (string | null);
    /**
     * 已加载插件自身是否为专项适配器；未加载时未知
     */
    isAdapter?: (boolean | null);
    providedScript?: (PluginProvidedScriptType | null);
    frontend?: (PluginFrontendInfo | null);
    /**
     * 插件包声明了可用的设置页界面（停用时也可据此显示管理入口）
     */
    hasSettingsUi?: boolean;
    /**
     * 停用本插件及其级联下游时会删除的配置领域
     */
    disableImpact?: Array<'scripts' | 'games' | 'plans' | 'tools'>;
    /**
     * 直接上游插件名（requires 的提供者）
     */
    dependsOn?: Array<string>;
    /**
     * requires 中当前找不到提供者的服务名
     */
    missingServices?: Array<string>;
    /**
     * 停用或重载时会一并拆掉的下游插件名
     */
    disableCascade?: Array<string>;
    /**
     * 卸载时会一并卸掉的下游插件名
     */
    uninstallCascade?: Array<string>;
};
