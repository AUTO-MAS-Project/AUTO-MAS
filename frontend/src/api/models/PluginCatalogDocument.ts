/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { PluginMeta_info } from './PluginMeta_info';
import type { PluginMeta_ui } from './PluginMeta_ui';
/**
 * 市场条目的配置投影，包含安装操作的显隐和可编辑属性。
 */
export type PluginCatalogDocument = {
    ui?: (PluginMeta_ui | null);
    /**
     * 目录项
     */
    info?: (PluginMeta_info | null);
    uid: string;
};

