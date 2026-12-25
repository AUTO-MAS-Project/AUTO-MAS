/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { BAAHConfigInput } from './BAAHConfigInput';
import type { GeneralConfigInput } from './GeneralConfigInput';
import type { MaaEndConfigInput } from './MaaEndConfigInput';
import type { OkNteConfigInput } from './OkNteConfigInput';
import type { ScriptEntryInput } from './ScriptEntryInput';
export type ScriptUpdateIn = {
    /**
     * 托管ID
     */
    scriptId: string;
    /**
     * 托管更新数据
     */
    data: (GeneralConfigInput | OkNteConfigInput | MaaEndConfigInput | BAAHConfigInput | ScriptEntryInput);
};
