/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
export type OkwwUserConfig_DataInput = {
    /**
     * 上次代理状态
     */
    LastProxyStatus?: ('未知' | '成功' | '失败' | '维护中' | '运行中' | null);
    /**
     * 上次代理日期
     */
    LastProxyDate?: (string | null);
    /**
     * 代理次数
     */
    ProxyTimes?: (number | null);
    /**
     * 上次运行的 ok-ww 任务名称；空值沿用历史任务序号
     */
    LastTaskName?: ('' | 'DailyTask' | 'CustomTask' | 'MultiAccountConfigTask' | null);
    /**
     * 上次运行的 ok-ww 任务序号（-t N）
     */
    LastTaskIndex?: (number | null);
};

