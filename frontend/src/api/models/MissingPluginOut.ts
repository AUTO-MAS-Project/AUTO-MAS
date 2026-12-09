/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
/**
 * 没能就绪的必需插件；插件 ID 或发行包名至少有一个。
 */
export type MissingPluginOut = {
    /**
     * 插件 ID，本批要求只给发行包名时为空
     */
    pluginName: (string | null);
    /**
     * 发行包名
     */
    packageName: (string | null);
    /**
     * 要求的版本范围，如 >=0.1.4
     */
    requiredVersion: (string | null);
    /**
     * 当前环境里的版本，未安装时为空
     */
    installedVersion: (string | null);
    /**
     * 未就绪原因
     */
    reason: MissingPluginOut.reason;
    /**
     * 要求来源：宿主核心、存量配置引用或本批操作
     */
    source: MissingPluginOut.source;
    /**
     * 加载或启用失败时的异常类型名，如 ImportError；不含异常正文，原文只进日志
     */
    errorType?: (string | null);
};
export namespace MissingPluginOut {
    /**
     * 未就绪原因
     */
    export enum reason {
        NOT_INSTALLED = 'not_installed',
        VERSION_MISMATCH = 'version_mismatch',
        LOAD_FAILED = 'load_failed',
        NOT_ENABLED = 'not_enabled',
        DISABLED = 'disabled',
    }
    /**
     * 要求来源：宿主核心、存量配置引用或本批操作
     */
    export enum source {
        CORE = 'core',
        CONFIG = 'config',
        OPERATION = 'operation',
    }
}

