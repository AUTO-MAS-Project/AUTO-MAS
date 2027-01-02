/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { SchedulerTaskTree } from './SchedulerTaskTree';
import type { TaskMode } from './TaskMode';
import type { TaskTriggerReason } from './TaskTriggerReason';
import type { WSTaskScriptIdentityData } from './WSTaskScriptIdentityData';
/**
 * 一次已结束运行的最终日志，供运行时未连接的客户端补看。
 */
export type TaskFinishedSnapshotItem = {
    task: SchedulerTaskTree;
    /**
     * 任务 ID
     */
    taskId: string;
    /**
     * 发起本任务的配置触发器后台任务 UUID
     */
    backgroundTaskId?: (string | null);
    /**
     * 可重跑的队列或单个托管 ID
     */
    targetId?: (string | null);
    /**
     * 脚本执行模式; 循环运行的脚本同样按 AutoProxy 执行
     */
    mode: TaskMode;
    /**
     * 任务触发原因
     */
    trigger?: TaskTriggerReason;
    /**
     * 脚本 ID
     */
    scriptId?: (string | null);
    /**
     * 用户 ID
     */
    userId?: (string | null);
    /**
     * 任务是否正在停止
     */
    stopping?: boolean;
    /**
     * 任务关联的托管静态标识
     */
    scripts?: Array<WSTaskScriptIdentityData>;
    /**
     * 任务当前日志
     */
    log?: string;
    /**
     * 日志基线序号，缺失时不能追加
     */
    logSeq?: (number | null);
    /**
     * 快照日志在来源中的起始行号
     */
    logFirstLine?: number;
    /**
     * 任务结果描述
     */
    result?: string;
    /**
     * 机器可读的任务结果
     */
    outcome: TaskFinishedSnapshotItem.outcome;
    /**
     * 任务错误信息
     */
    error?: (string | null);
    /**
     * 结束时间，主机本地时间
     */
    finishedAt: string;
};
export namespace TaskFinishedSnapshotItem {
    /**
     * 机器可读的任务结果
     */
    export enum outcome {
        SUCCESS = 'success',
        ERROR = 'error',
        CANCELLED = 'cancelled',
    }
}
