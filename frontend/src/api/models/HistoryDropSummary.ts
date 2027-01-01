/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
/**
 * 按物品合并后的掉落汇总；关卡与托管分项用于查看来源分布。
 */
export type HistoryDropSummary = {
    item: string;
    count: number;
    by_stage?: Record<string, number>;
    by_script?: Record<string, number>;
};
