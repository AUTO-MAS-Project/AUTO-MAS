/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { BAAHUserConfig } from './BAAHUserConfig';
import type { ConfigEditorContext } from './ConfigEditorContext';
import type { GeneralUserConfig } from './GeneralUserConfig';
import type { MaaEndUserConfig } from './MaaEndUserConfig';
import type { OkNteUserConfig } from './OkNteUserConfig';
import type { UserEntry } from './UserEntry';
import type { UserIndexItem } from './UserIndexItem';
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
    data: Record<string, (GeneralUserConfig | OkNteUserConfig | MaaEndUserConfig | BAAHUserConfig | UserEntry)>;
};
