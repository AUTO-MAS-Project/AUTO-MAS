/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
export type GlobalConfig_DesktopSession = {
    /**
     * 新建桌面分身时临时抑制部分自启动项
     */
    SuppressStartupApps?: (boolean | null);
    /**
     * 独占使用电脑时扩展分身自启动抑制范围
     */
    SuppressSharedStartup?: (boolean | null);
    /**
     * 打开桌面分身并启动任务时一并派发的队列和托管，按派发顺序排列
     */
    StartOnOpen?: (Array<string> | null);
};
