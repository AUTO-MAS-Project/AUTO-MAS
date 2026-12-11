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
        MSSPLAN_CONFIG = 'MSSPlanConfig',
        MAA_END_PLAN_CONFIG = 'MaaEndPlanConfig',
        OKWW_PLAN_CONFIG = 'OkwwPlanConfig',
        OK_NTE_PLAN_CONFIG = 'OkNtePlanConfig',
    }
}
