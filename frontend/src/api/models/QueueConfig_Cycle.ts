/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
export type QueueConfig_Cycle = {
    /**
     * 间隔从上次开跑算起，还是从上次跑完算起；跑完算的由旁听改下次时间
     */
    IntervalAnchor?: ('start' | 'finish' | null);
    /**
     * 队列循环触发间隔，单位分钟
     */
    IntervalMinutes?: (number | null);
    /**
     * 循环计时基准：上次受理触发或重置的时间，按间隔推算下次触发
     */
    readonly LastRunAt?: (string | null);
    /**
     * 下次循环触发时间，优先取手动指定值，否则按计时基准推算
     */
    readonly NextRunAt?: (string | null);
    /**
     * 手动指定的下次循环触发时间；为空时按计时基准和间隔推算
     */
    NextRunAtOverride?: (string | null);
    /**
     * 重置循环计时，将计时基准设为现在并恢复按间隔推算
     */
    readonly ResetTimer?: (string | null);
};
