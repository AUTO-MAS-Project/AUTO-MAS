/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
/**
 * QQ 官方机器人通知绑定状态，不返回任何凭据。
 */
export type OpenClawQQStatusOut = {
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
     * 是否启用 QQ 官方机器人通知
     */
    enabled?: boolean;
    /**
     * QQ 官方机器人是否已绑定且凭据可用
     */
    connected?: boolean;
    /**
     * 消息网关状态：disconnected、connecting、connected、reconnecting 或 error
     */
    state?: string;
    /**
     * 可本地化的错误标识；凭据被平台拒绝时为 invalid_credentials
     */
    errorCode?: string;
};
