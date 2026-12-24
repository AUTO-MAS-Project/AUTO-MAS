/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { PowerSignal } from './PowerSignal';
export type QueueConfig_Info = {
    /**
     * 完成后操作
     */
    AfterAccomplish?: (PowerSignal | null);
    /**
     * 完成后操作倒计时，单位分钟，最少 1 分钟，不叠加其他等待
     */
    AfterAccomplishDelay?: (number | null);
    /**
     * 是否启用队列循环触发，可与定时和软件启动触发同时启用
     */
    CycleEnabled?: (boolean | null);
    /**
     * 接在别的队列后面时，等它跑完隔几分钟；0 是紧接着，算同一串
     */
    FollowMinutes?: (number | null);
    /**
     * 接在哪条队列后面；它跑完时打开这一条的循环、排到几分钟后，0 分钟的直接排队等着开
     */
    FollowQueueId?: (string | null);
    /**
     * 队列级运行后脚本: 运行结束后执行一次, 先于「完成后操作」
     */
    IfScriptAfterTask?: (boolean | null);
    /**
     * 队列级运行前脚本: 每次任务快照开始时执行一次
     */
    IfScriptBeforeTask?: (boolean | null);
    /**
     * 队列名称
     */
    Name?: (string | null);
    /**
     * 在时间轴上停用时记下原来开着的触发方式；定时器不看它，有值就不再接在别的队列后面跑
     */
    PausedTriggers?: (Array<'Time' | 'Cycle' | 'Always' | 'DailyFirst'> | null);
    /**
     * 队列运行后脚本路径
     */
    ScriptAfterTask?: (string | null);
    /**
     * 队列运行前脚本路径
     */
    ScriptBeforeTask?: (string | null);
    /**
     * 是否在启动时自动运行
     */
    StartUpMode?: ('Never' | 'Always' | 'DailyFirst' | null);
    /**
     * 是否启用定时启动
     */
    TimeEnabled?: (boolean | null);
};
