/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
export type GlobalConfig_DesktopSession = {
    /**
     * 任务创建的分身空闲后的收尾方式
     */
    IdleClosePolicy?: ('logoff' | 'disconnect' | 'keep' | null);
    /**
     * 打开桌面分身并启动任务时一并派发的队列和托管，按派发顺序排列
     */
    StartOnOpen?: (Array<string> | null);
};
