/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
export type PlanCreateIn = {
    type: PlanCreateIn.type;
    scriptId?: (string | null);
};
export namespace PlanCreateIn {
    export enum type {
        UNIVERSAL_PLAN = 'UniversalPlan',
        MAA_END_PLAN = 'MaaEndPlan',
        OK_NTE_PLAN = 'OkNtePlan',
        MAA_PLAN_CONFIG = 'MaaPlanConfig',
        OK_NTE_PLAN_CONFIG = 'OkNtePlanConfig',
        OKWW_PLAN_CONFIG = 'OkwwPlanConfig',
        MAA_END_PLAN_CONFIG = 'MaaEndPlanConfig',
        MSSPLAN_CONFIG = 'MSSPlanConfig',
    }
}
