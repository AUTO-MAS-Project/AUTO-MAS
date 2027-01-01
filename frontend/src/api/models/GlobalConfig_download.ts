/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
export type GlobalConfig_download = {
    /**
     * 统一下载并发上限
     */
    max_running?: (number | null);
    /**
     * 下载缓存容量上限（MB），超限时仅回收零引用文件
     */
    cache_mb?: (number | null);
    /**
     * 共享增量基线缓存容量上限（MB），支持 stable 基线保护
     */
    baseline_cache_mb?: (number | null);
    /**
     * 网络失败最大尝试次数
     */
    attempts?: (number | null);
    /**
     * 下载重试退避初始秒数
     */
    retry_delay?: (number | null);
    /**
     * 后台预下载最大并发槽位
     */
    prefetch_max_running?: (number | null);
    /**
     * 是否启用后台预下载限速，避免游戏期间抢占带宽
     */
    prefetch_rate_limit_enabled?: (boolean | null);
    /**
     * 后台预下载限速（KB/s，默认 1024 即 1 MB/s，0 表示不限速）
     */
    prefetch_rate_limit_kbps?: (number | null);
};
