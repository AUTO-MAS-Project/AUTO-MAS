/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
export type QueueConfig_CycleInput = {
    /**
     * 间隔从上次开跑算起，还是从上次跑完算起；跑完算的由旁听改下次时间
     */
    IntervalAnchor?: ('start' | 'finish' | null);
    /**
     * 队列循环触发间隔，单位分钟
     */
    IntervalMinutes?: (number | null);
    /**
     * 手动指定的下次循环触发时间；为空时按计时基准和间隔推算
     */
    NextRunAtOverride?: (string | null);
    /**
     * 重置循环计时，将计时基准设为现在并恢复按间隔推算
     */
    ResetTimer?: (boolean | null);
};
