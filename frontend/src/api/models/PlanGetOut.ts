/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { ConfigEditorContext } from './ConfigEditorContext';
import type { PlanConfigData } from './PlanConfigData';
import type { PlanIndexItem } from './PlanIndexItem';
export type PlanGetOut = {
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
     * 计划索引列表
     */
    index: Array<PlanIndexItem>;
    /**
     * 计划列表或单个计划数据
     */
    data: Record<string, PlanConfigData>;
};

