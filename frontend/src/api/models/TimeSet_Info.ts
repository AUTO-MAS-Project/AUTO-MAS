/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
export type TimeSet_Info = {
    /**
     * 定时类型：每周或按日历间隔天数
     */
    schedule_type?: ('weekly' | 'calendar_interval' | null);
    /**
     * 日历定时起始日期，当天为第一次执行
     */
    start_date?: (string | null);
    /**
     * 日历定时间隔天数，按本地日期计算
     */
    interval_days?: (number | null);
    /**
     * 日历定时的本地钟点，不带日期或时区；空值兼容旧配置的 Time
     */
    local_time?: (string | null);
    /**
     * 下一次定时执行的完整日期时间
     */
    readonly next_run_at?: (string | null);
    /**
     * 执行周期
     */
    Days?: (Array<'Monday' | 'Tuesday' | 'Wednesday' | 'Thursday' | 'Friday' | 'Saturday' | 'Sunday'> | null);
    /**
     * 是否启用
     */
    Enabled?: (boolean | null);
    /**
     * 执行时间
     */
    Time?: (string | null);
};
