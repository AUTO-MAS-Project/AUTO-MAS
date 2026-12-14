/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { BAAHConfig } from './BAAHConfig';
import type { ConfigEditorContext } from './ConfigEditorContext';
import type { GeneralConfig } from './GeneralConfig';
import type { MaaEndConfig } from './MaaEndConfig';
import type { OkNteConfig } from './OkNteConfig';
import type { ScriptEntry } from './ScriptEntry';
import type { ScriptIndexItem } from './ScriptIndexItem';
export type ScriptGetOut = {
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
     * 托管索引列表
     */
    index: Array<ScriptIndexItem>;
    /**
     * 托管数据字典, key来自于index列表的uid
     */
    data: Record<string, (GeneralConfig | OkNteConfig | MaaEndConfig | BAAHConfig | ScriptEntry)>;
};
