/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
/**
 * 直控保存用游戏启动参数（支持单字段增量提交，缺省字段不写回）。
 */
export type ZzzOdNativeLaunchArgsPatch = {
    /**
     * 启动参数总开关（关闭时一条龙启动游戏不带任何参数）
     */
    launch_argument?: (boolean | null);
    /**
     * 窗口尺寸
     */
    screen_size?: ('1920x1080' | '2560x1440' | '3840x2160' | null);
    /**
     * 全屏模式：0=窗口化 1=全屏
     */
    full_screen?: ('0' | '1' | null);
    /**
     * 无边框窗口（-popupwindow）
     */
    popup_window?: (boolean | null);
    /**
     * DX12 启动（写回时把 -use-d3d12 合并进高级参数）
     */
    dx12?: (boolean | null);
    /**
     * 显示器序号
     */
    monitor?: ('1' | '2' | '3' | '4' | null);
    /**
     * 高级参数（原样透传给一条龙拼接，上游不解析）
     */
    launch_argument_advance?: (string | null);
};
