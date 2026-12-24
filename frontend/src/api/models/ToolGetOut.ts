/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { ConfigEditorContext } from './ConfigEditorContext';
import type { ToolDocument } from './ToolDocument';
export type ToolGetOut = {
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
    data: ToolDocument;
};
