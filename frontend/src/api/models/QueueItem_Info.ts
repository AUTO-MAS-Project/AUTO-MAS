/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
export type QueueItem_Info = {
    /**
     * 执行会话
     */
    ExecutionSession?: (string | null);
    /**
     * 托管 ID
     */
    ScriptId?: (string | null);
    /**
     * 指定账号 ID，空值表示全部账号
     */
    UserIds?: (Array<string> | null);
    /**
     * 时间轴上画在第几条后台行，空值为第一条
     */
    BackgroundRow?: (string | null);
    /**
     * 时间轴上预计几分钟，只影响画多长
     */
    ExpectedMinutes?: (number | null);
};
