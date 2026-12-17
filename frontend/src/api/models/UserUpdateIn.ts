/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { BAAHUserConfigInput } from './BAAHUserConfigInput';
import type { GeneralUserConfigInput } from './GeneralUserConfigInput';
import type { MaaEndUserConfigInput } from './MaaEndUserConfigInput';
import type { OkNteUserConfigInput } from './OkNteUserConfigInput';
import type { UserEntryInput } from './UserEntryInput';
export type UserUpdateIn = {
    /**
     * 所属托管ID
     */
    scriptId: string;
    /**
     * 账号ID
     */
    userId: string;
    /**
     * 账号更新数据
     */
    data: (GeneralUserConfigInput | OkNteUserConfigInput | MaaEndUserConfigInput | BAAHUserConfigInput | UserEntryInput);
};
