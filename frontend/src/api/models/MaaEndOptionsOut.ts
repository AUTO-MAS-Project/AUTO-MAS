/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { ComboBoxItem } from './ComboBoxItem';
import type { MaaEndAutoCollectGroup } from './MaaEndAutoCollectGroup';
import type { MaaEndEssenceTargetGroup } from './MaaEndEssenceTargetGroup';
import type { MaaEndInventoryOptions } from './MaaEndInventoryOptions';
export type MaaEndOptionsOut = {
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
    /**
     * MaaEnd 原生 PC 启动服务器选项
     */
    servers?: Array<ComboBoxItem>;
    /**
     * 当前 MaaEnd 支持的危境预演任务
     */
    crisisDrills?: Array<ComboBoxItem>;
    /**
     * 上游库存目标选项，旧版不支持时为空
     */
    inventory?: (MaaEndInventoryOptions | null);
    /**
     * 支持 MaaEnd 原生启动的控制器
     */
    launchGameControllers?: Array<string>;
    /**
     * 支持独立游戏显示设置的控制器
     */
    gameSettingControllers?: Array<string>;
    /**
     * 当前 MaaEnd 声明支持云终末地网页端的任务
     */
    cloudWebTasks?: Array<string>;
    /**
     * MaaEnd 资源声明的项目名称
     */
    projectName?: string;
    /**
     * MaaEnd 资源声明的项目版本
     */
    projectVersion?: string;
    /**
     * MaaEnd 自动采集地区与分类
     */
    autoCollectGroups?: Array<MaaEndAutoCollectGroup>;
    /**
     * 从游戏 Unity 注册表读取的原始分辨率
     */
    originalResolution?: (string | null);
    /**
     * 从游戏注册表读取的原始显示模式
     */
    originalDisplayType?: ('Window' | 'Fullscreen' | null);
    /**
     * MaaEnd 控制器选项
     */
    controllers: Array<ComboBoxItem>;
    /**
     * 控制器协议类型映射
     */
    controllerTypes: Record<string, string>;
    /**
     * MaaEnd 基质刷取地点选项
     */
    essenceLocations: Array<ComboBoxItem>;
    /**
     * MaaEnd 基质刷取模式选项
     */
    essenceMenus: Array<ComboBoxItem>;
    /**
     * MaaEnd 基质目标武器分组
     */
    essenceTargetWeaponGroups: Array<MaaEndEssenceTargetGroup>;
};
