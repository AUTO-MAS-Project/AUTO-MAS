/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
export type HSRUpdateIn = {
    /**
     * HSR 托管配置 ID
     */
    scriptId: string;
    /**
     * 要操作的外部脚本引擎
     */
    engine: HSRUpdateIn.engine;
    /**
     * check 只查版本，apply 检查并安装更新
     */
    action?: HSRUpdateIn.action;
};
export namespace HSRUpdateIn {
    /**
     * 要操作的外部脚本引擎
     */
    export enum engine {
        M7A = 'M7A',
        SRA = 'SRA',
    }
    /**
     * check 只查版本，apply 检查并安装更新
     */
    export enum action {
        CHECK = 'check',
        APPLY = 'apply',
    }
}
