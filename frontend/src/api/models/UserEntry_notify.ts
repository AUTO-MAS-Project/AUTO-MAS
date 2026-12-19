/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
export type UserEntry_notify = {
    /**
     * 是否启用用户通知
     */
    enabled?: (boolean | null);
    /**
     * 是否发送邮件通知
     */
    if_send_mail?: (boolean | string | null);
    /**
     * 邮件接收地址
     */
    to_address?: (string | null);
    /**
     * 是否启用 Server 酱
     */
    if_server_chan?: (boolean | string | null);
    /**
     * Server 酱推送密钥
     */
    server_chan_key?: (string | null);
};
