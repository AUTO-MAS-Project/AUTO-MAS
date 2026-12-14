/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
/**
 * 没能就绪的必需插件，键与 T01 失败证据的 missingPackages 对齐。
 */
export type MissingPackageOut = {
    /**
     * 发行包名
     */
    packageName: (string | null);
    /**
     * 插件 ID，本批要求只给发行包名时为空
     */
    pluginId: (string | null);
    /**
     * 当前环境里的版本，未安装时为空
     */
    installedVersion: (string | null);
    /**
     * 未就绪原因
     */
    reason: MissingPackageOut.reason;
    /**
     * 加载或启用失败时的异常类型名，如 ImportError；不含异常正文，原文只进日志
     */
    errorType?: (string | null);
};
export namespace MissingPackageOut {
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
}
