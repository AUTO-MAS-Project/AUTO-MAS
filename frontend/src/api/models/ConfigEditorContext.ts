/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { BackupTargetHint } from './BackupTargetHint';
import type { ConfigBlockOut } from './ConfigBlockOut';
import type { FrontendSurfaceMount } from './FrontendSurfaceMount';
/**
 * 单项编辑的身份及宿主能力；字段提示由配置节点的 ui 提供。
 */
export type ConfigEditorContext = {
    autoSave?: boolean;
    configUid: string;
    locked?: boolean;
    i18nNamespace?: (string | null);
    pluginName?: (string | null);
    backupTargets?: Array<BackupTargetHint>;
    nativeSession?: ('view' | 'config' | null);
    frontendSurfaces?: Record<string, FrontendSurfaceMount>;
    extraPages?: Record<string, FrontendSurfaceMount>;
    blocks?: (Array<ConfigBlockOut> | null);
};

