/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
export type GlobalConfig_DesktopSession = {
    /**
     * 新建桌面分身时临时抑制当前用户的部分自启应用
     */
    SuppressStartupApps?: (boolean | null);
    /**
     * 打开桌面分身并启动任务时一并派发的队列和托管，按派发顺序排列
     */
    StartOnOpen?: (Array<string> | null);
};
