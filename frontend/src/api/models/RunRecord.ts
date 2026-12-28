/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { RunStatus } from './RunStatus';
import type { RunUserRecord } from './RunUserRecord';
export type RunRecord = {
    /**
     * 记录 ID：托管是运行树里节点的 ID，脚本文件是任务 ID 后面加 /before 或 /after，只有脚本文件的队列就是任务 ID
     */
    recordId: string;
    /**
     * 任务 ID
     */
    taskId: string;
    /**
     * 队列 ID，直接跑托管时为空
     */
    queueId: (string | null);
    /**
     * 队列项 ID，直接跑托管的、脚本文件的为空
     */
    queueItemId: (string | null);
    /**
     * 托管 ID，脚本文件为空
     */
    scriptId: (string | null);
    /**
     * 托管名或文件名
     */
    scriptName: string;
    /**
     * 脚本文件，托管为空
     */
    scriptFile: (string | null);
    /**
     * 脚本文件在队列的运行前还是运行后，托管为空
     */
    fileRole?: ('before' | 'after' | null);
    /**
     * 在哪一行跑
     */
    lane: string;
    /**
     * 触发方式
     */
    trigger: string;
    /**
     * 这一次的账号
     */
    users: Array<RunUserRecord>;
    /**
     * 受理时刻
     */
    acceptedAt: string;
    /**
     * 原定几点，排过队的才有，比受理早
     */
    plannedAt?: (string | null);
    /**
     * 轮到它的时刻，跳过的为空
     */
    dueAt: (string | null);
    /**
     * 开跑时刻，没跑起来为空
     */
    startedAt: (string | null);
    /**
     * 结束时刻
     */
    endedAt: string;
    /**
     * 结果
     */
    status: RunStatus;
    /**
     * 没跑完软件就退出了；结束时刻是最后一次知道它还在跑的时刻
     */
    interrupted?: boolean;
};
