/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { JsonValue } from './JsonValue';
import type { TagItem } from './TagItem';
import type { UiHintsMap } from './UiHintsMap';
import type { UiSection } from './UiSection';
import type { UiStep } from './UiStep';
import type { UiTablesList } from './UiTablesList';
export type GameEntry_ui = {
    readonly hints?: (UiHintsMap | null);
    readonly tables?: (UiTablesList | null);
    readonly steps?: (Array<UiStep> | null);
    readonly sections?: (Record<string, UiSection> | null);
    readonly tag?: (TagItem | null);
    /**
     * 游戏是否正在使用
     */
    readonly in_use?: (boolean | null);
    /**
     * 组件维护状态
     */
    readonly maintenance?: (Record<string, JsonValue> | null);
};
