/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
export type ShareAppearanceUploadIn = {
    /**
     * 资源分类: theme 主题, mascot 独立桌宠
     */
    categoryKey?: ShareAppearanceUploadIn.categoryKey;
    /**
     * 确认上传时的数据中心账号
     */
    username?: (string | null);
    /**
     * 本地外观 ZIP 路径
     */
    zipPath: string;
    /**
     * 外观名称, 只在新建时使用
     */
    displayName?: string;
    /**
     * 资源描述
     */
    description?: string;
    /**
     * 变更说明
     */
    changeNote?: string;
    /**
     * 已上传文件的 ID, 非空表示给该文件发新版本
     */
    fileId?: (number | null);
    /**
     * 封面图片路径, coverMode 为 custom 时使用
     */
    coverPath?: (string | null);
    /**
     * 封面来源: package 用外观包的 preview, custom 用 coverPath, inherit 沿用AUTO-MAS 数据中心上的封面 (只能用于新版本); 为空时有 coverPath 按 custom, 否则按 package
     */
    coverMode?: ('package' | 'custom' | 'inherit' | null);
};
export namespace ShareAppearanceUploadIn {
    /**
     * 资源分类: theme 主题, mascot 独立桌宠
     */
    export enum categoryKey {
        THEME = 'theme',
        MASCOT = 'mascot',
    }
}
