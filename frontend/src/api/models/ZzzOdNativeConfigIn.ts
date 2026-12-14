/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { ZzzOdNativeLaunchArgsPatch } from './ZzzOdNativeLaunchArgsPatch';
import type { ZzzOdNativeTaskIn } from './ZzzOdNativeTaskIn';
/**
 * 直控模式：保存所选实例的原生配置（可选增量，缺省字段不写回）。
 */
export type ZzzOdNativeConfigIn = {
    /**
     * 所属托管ID
     */
    scriptId: string;
    /**
     * 目标实例下标（写入其原生配置）
     */
    instanceIdx: number;
    /**
     * 账号字段名 → 值（白名单过滤；缺省不写回）
     */
    account?: (Record<string, string> | null);
    /**
     * 整表替换任务编排（顺序即执行顺序；缺省不写回，与 taskOrder/taskToggle 互斥）
     */
    tasks?: (Array<ZzzOdNativeTaskIn> | null);
    /**
     * 显式排序任务 ID 顺序（保留磁盘最新开关状态与隐藏历史项；与 tasks/taskToggle 互斥）
     */
    taskOrder?: (Array<string> | null);
    /**
     * 排序前客户端看到的可见任务 ID 顺序（冲突时返回 409 并附带最新原生配置）
     */
    expectedTaskOrder?: (Array<string> | null);
    /**
     * 单项任务开关（基于磁盘最新 _group.yml 合并写回，不把其他未落盘新任务写入；与 tasks/taskOrder 互斥）
     */
    taskToggle?: (ZzzOdNativeTaskIn | null);
    /**
     * 运行实例（仅运行当前/全部实例，白名单校验后写回 one_dragon.yml；缺省不写回）
     */
    instanceRun?: (string | null);
    /**
     * 游戏结束后操作（无/关闭游戏/关机，白名单校验后写回 one_dragon.yml；缺省不写回）
     */
    afterDone?: (string | null);
    /**
     * 游戏启动参数（支持单字段增量提交；缺省不写回）
     */
    launchArgs?: (ZzzOdNativeLaunchArgsPatch | null);
};
