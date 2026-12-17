/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { PluginCodeDrift } from './PluginCodeDrift';
import type { PluginState } from './PluginState';
export type PluginRecord_info = {
    /**
     * 发行包名
     */
    readonly package_name?: (string | null);
    /**
     * 插件名
     */
    readonly plugin_name?: (string | null);
    /**
     * 版本
     */
    readonly version?: (string | null);
    /**
     * 文档 URL
     */
    readonly docs_url?: (string | null);
    /**
     * 主页 URL
     */
    readonly homepage?: (string | null);
    /**
     * 源码仓库 URL
     */
    readonly repository?: (string | null);
    /**
     * 作者
     */
    readonly author?: (string | null);
    /**
     * 许可证
     */
    readonly license?: (string | null);
    /**
     * 发行包依赖
     */
    readonly requires_dist?: (Array<string> | null);
    readonly display_name?: (string | null);
    readonly description?: (string | null);
    readonly tags?: (Array<string> | null);
    /**
     * 可 import 的顶层包名；发现刷新写入；load 读 __init__.PLUGIN
     */
    readonly import_name?: (string | null);
    /**
     * 硬依赖服务名（load 后由类属性写入；启用级联）
     */
    readonly requires?: (Array<string> | null);
    /**
     * 弱依赖服务名（load 后由类属性写入；缺失降级）
     */
    readonly wants?: (Array<string> | null);
    /**
     * 发现源：installed | local
     */
    readonly source?: (string | null);
    /**
     * 插件状态（PluginState；Manager 回写）
     */
    readonly state?: (PluginState | null);
    /**
     * 生命周期语境（LifecycleContext；Manager 写入，非 Trigger）
     */
    readonly lifecycle_context?: (string | null);
    /**
     * 是否启用（意图；Manager 回写）
     */
    readonly enabled?: (boolean | null);
    /**
     * 最近错误
     */
    readonly last_error?: (string | null);
    /**
     * 是否核心插件
     */
    readonly is_core?: (boolean | null);
    /**
     * 是否本地目录插件
     */
    readonly is_local?: (boolean | null);
    /**
     * 与最近一次发现/磁盘的差异：normal=一致；needs_reload=需重载；package_removed=包缺失
     */
    readonly code_drift?: (PluginCodeDrift | null);
    /**
     * 启用（写 True 开闸）
     */
    readonly enable?: (string | null);
    /**
     * 禁用（写 True 开闸）
     */
    readonly disable?: (string | null);
    /**
     * 重载（写 True 开闸）
     */
    readonly reload?: (string | null);
    /**
     * 卸载（写 True 开闸）
     */
    readonly uninstall?: (string | null);
};
