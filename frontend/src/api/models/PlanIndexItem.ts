/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
export type PlanIndexItem = {
    /**
     * 唯一标识符
     */
    uid: string;
    /**
     * 配置类型
     */
    type: PlanIndexItem.type;
};
export namespace PlanIndexItem {
    /**
     * 配置类型
     */
    export enum type {
        UNIVERSAL_PLAN_CONFIG = 'UniversalPlanConfig',
        MAA_END_PLAN_CONFIG = 'MaaEndPlanConfig',
        OK_NTE_PLAN_CONFIG = 'OkNtePlanConfig',
        MAA_PLAN_CONFIG = 'MaaPlanConfig',
        OKWW_PLAN_CONFIG = 'OkwwPlanConfig',
        MSSPLAN_CONFIG = 'MSSPlanConfig',
    }
}
