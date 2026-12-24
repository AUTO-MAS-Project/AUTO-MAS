/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
/**
 * 宿主调度界面的补充信息。实际执行目标和模式切换回退仍只读取运行树。
 */
export type SchedulerSessionHint = {
    username?: (string | null);
    temporaryKind?: ('main' | 'child_session' | 'local_user' | null);
};
