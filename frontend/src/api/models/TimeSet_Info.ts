/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
export type TimeSet_Info = {
    /**
     * 执行周期
     */
    Days?: (Array<'Monday' | 'Tuesday' | 'Wednesday' | 'Thursday' | 'Friday' | 'Saturday' | 'Sunday'> | null);
    /**
     * 是否启用
     */
    Enabled?: (boolean | null);
    /**
     * 只在这一天跑一次；调度照星期触发，跑完或者过期由旁边的清理删掉
     */
    OnceDate?: (string | null);
    /**
     * 执行时间
     */
    Time?: (string | null);
};
