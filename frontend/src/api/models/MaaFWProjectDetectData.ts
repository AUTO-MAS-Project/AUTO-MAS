/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
export type MaaFWProjectDetectData = {
    /**
     * 目录能不能作为 MFW 项目导入：先过来源目录字段的校验（禁用目录等），再用导入时同一个解析器读 interface
     */
    loadable?: boolean;
    /**
     * interface.json 的 label，没有或是翻译键时取 name
     */
    name?: (string | null);
    /**
     * interface.json 的 version
     */
    version?: (string | null);
    /**
     * 不能导入时的原因
     */
    error?: (string | null);
};
