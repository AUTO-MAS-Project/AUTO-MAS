/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { UserEntry_gameInput } from './UserEntry_gameInput';
import type { UserEntry_infoInput } from './UserEntry_infoInput';
import type { UserEntry_notifyInput } from './UserEntry_notifyInput';
export type UserEntryInput = {
    /**
     * 游戏与设备
     */
    game?: (UserEntry_gameInput | null);
    /**
     * 用户信息
     */
    info?: (UserEntry_infoInput | null);
    /**
     * 用户通知
     */
    notify?: (UserEntry_notifyInput | null);
};
