/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { UserEntry_game } from './UserEntry_game';
import type { UserEntry_info } from './UserEntry_info';
import type { UserEntry_notify } from './UserEntry_notify';
import type { UserEntry_ui } from './UserEntry_ui';
export type UserEntry = {
    ui?: (UserEntry_ui | null);
    /**
     * 游戏与设备
     */
    game?: (UserEntry_game | null);
    /**
     * 用户信息
     */
    info?: (UserEntry_info | null);
    /**
     * 用户通知
     */
    notify?: (UserEntry_notify | null);
};
