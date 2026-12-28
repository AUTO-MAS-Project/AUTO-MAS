/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
export type QueueConfig_CycleInput = {
    /**
     * 间隔从上次循环受理算起，还是从上次跑完算起；从跑完算的，怎么开的都算
     */
    IntervalAnchor?: ('start' | 'finish' | null);
    /**
     * 队列循环触发间隔，单位分钟
     */
    IntervalMinutes?: (number | null);
    /**
     * 指定的下次循环触发时间，用户指定的或后端排好的；为空时按计时基准和间隔推算
     */
    NextRunAtOverride?: (string | null);
    /**
     * 重置循环计时，将计时基准设为现在并恢复按间隔推算
     */
    ResetTimer?: (boolean | null);
};
