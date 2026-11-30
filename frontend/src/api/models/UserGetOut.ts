/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { BAAHUserConfig } from './BAAHUserConfig';
import type { BetterGIUserConfig } from './BetterGIUserConfig';
import type { ConfigEditorContext } from './ConfigEditorContext';
import type { GeneralUserConfig } from './GeneralUserConfig';
import type { HSRUserConfig } from './HSRUserConfig';
import type { M9AUserConfig } from './M9AUserConfig';
import type { MaaEndUserConfig } from './MaaEndUserConfig';
import type { MaaFWUserConfig } from './MaaFWUserConfig';
import type { MaaUserConfig } from './MaaUserConfig';
import type { MSSUserConfig } from './MSSUserConfig';
import type { OkNteUserConfig } from './OkNteUserConfig';
import type { OkwwUserConfig } from './OkwwUserConfig';
import type { SrcUserConfig } from './SrcUserConfig';
import type { UserIndexItem } from './UserIndexItem';
import type { WhimboxUserConfig } from './WhimboxUserConfig';
import type { ZzzOdUserConfig } from './ZzzOdUserConfig';
export type UserGetOut = {
    /**
     * 状态码
     */
    code?: number;
    /**
     * 操作状态
     */
    status?: string;
    /**
     * 操作消息
     */
    message?: string;
    uiSources?: Array<string>;
    editor?: (ConfigEditorContext | null);
    /**
     * 账号索引列表
     */
    index: Array<UserIndexItem>;
    /**
     * 账号数据字典, key来自于index列表的uid
     */
    data: Record<string, (SrcUserConfig | GeneralUserConfig | OkwwUserConfig | OkNteUserConfig | MaaEndUserConfig | M9AUserConfig | MaaFWUserConfig | HSRUserConfig | BetterGIUserConfig | ZzzOdUserConfig | BAAHUserConfig | WhimboxUserConfig | MSSUserConfig | MaaUserConfig)>;
};

