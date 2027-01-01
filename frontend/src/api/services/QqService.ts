/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { OpenClawQQCredentialsIn } from '../models/OpenClawQQCredentialsIn';
import type { OpenClawQQCredentialsOut } from '../models/OpenClawQQCredentialsOut';
import type { OpenClawQQGroupsOut } from '../models/OpenClawQQGroupsOut';
import type { OpenClawQQQrCheckIn } from '../models/OpenClawQQQrCheckIn';
import type { OpenClawQQQrCheckOut } from '../models/OpenClawQQQrCheckOut';
import type { OpenClawQQQrStartOut } from '../models/OpenClawQQQrStartOut';
import type { OpenClawQQStatusOut } from '../models/OpenClawQQStatusOut';
import type { OpenClawQQTargetIn } from '../models/OpenClawQQTargetIn';
import type { OutBase } from '../models/OutBase';
import type { CancelablePromise } from '../core/CancelablePromise';
import { OpenAPI } from '../core/OpenAPI';
import { request as __request } from '../core/request';
export class QqService {
    /**
     * 查询 QQ 通知接收位置及自动记录的群
     * 只返回自动记录的群和已保存的模式，不枚举 QQ 联系人。
     * @returns OpenClawQQGroupsOut Successful Response
     * @throws ApiError
     */
    public static getGroupsApiSettingOpenclawQqGroupsPost(): CancelablePromise<OpenClawQQGroupsOut> {
        return __request(OpenAPI, {
            method: 'POST',
            url: '/api/setting/openclaw-qq/groups',
        });
    }
    /**
     * 选择 QQ 通知接收位置
     * 验证绑定版本后保存通知模式与可选的群控制白名单。
     * @param requestBody
     * @returns OpenClawQQGroupsOut Successful Response
     * @throws ApiError
     */
    public static setTargetApiSettingOpenclawQqTargetPost(
        requestBody: OpenClawQQTargetIn,
    ): CancelablePromise<OpenClawQQGroupsOut> {
        return __request(OpenAPI, {
            method: 'POST',
            url: '/api/setting/openclaw-qq/target',
            body: requestBody,
            mediaType: 'application/json',
            errors: {
                422: `Validation Error`,
            },
        });
    }
    /**
     * 查询 QQ 官方机器人绑定状态
     * 返回 QQ 绑定及网关状态，不返回协议凭据。
     *
     * connected 表示凭据已绑定且未被平台拒绝；state 表示网关是连接中、
     * 已连接、重连中还是凭据错误；凭据错误时 errorCode 为 invalid_credentials。
     * @returns OpenClawQQStatusOut Successful Response
     * @throws ApiError
     */
    public static getStatusApiSettingOpenclawQqStatusPost(): CancelablePromise<OpenClawQQStatusOut> {
        return __request(OpenAPI, {
            method: 'POST',
            url: '/api/setting/openclaw-qq/status',
        });
    }
    /**
     * 创建 QQ 官方机器人登录二维码
     * 创建二维码；App ID 和客户端密钥只在后台登录确认后保存。
     * @returns OpenClawQQQrStartOut Successful Response
     * @throws ApiError
     */
    public static startLoginApiSettingOpenclawQqLoginStartPost(): CancelablePromise<OpenClawQQQrStartOut> {
        return __request(OpenAPI, {
            method: 'POST',
            url: '/api/setting/openclaw-qq/login/start',
        });
    }
    /**
     * 查询 QQ 官方机器人登录状态
     * 轮询二维码与消息网关状态。
     *
     * 扫码确认后先保存凭据，此时可能返回 state=connecting、connected=false；
     * 网关 READY 后返回 state=connected、connected=true。网关等待超时
     * 返回 state=error，但绑定凭据仍保留，后台继续重连。
     * @param requestBody
     * @returns OpenClawQQQrCheckOut Successful Response
     * @throws ApiError
     */
    public static checkLoginApiSettingOpenclawQqLoginCheckPost(
        requestBody: OpenClawQQQrCheckIn,
    ): CancelablePromise<OpenClawQQQrCheckOut> {
        return __request(OpenAPI, {
            method: 'POST',
            url: '/api/setting/openclaw-qq/login/check',
            body: requestBody,
            mediaType: 'application/json',
            errors: {
                422: `Validation Error`,
            },
        });
    }
    /**
     * 解除 QQ 官方机器人绑定
     * 解除绑定并清理本地保存的 QQ 协议状态。
     * @returns OutBase Successful Response
     * @throws ApiError
     */
    public static unbindApiSettingOpenclawQqUnbindPost(): CancelablePromise<OutBase> {
        return __request(OpenAPI, {
            method: 'POST',
            url: '/api/setting/openclaw-qq/unbind',
        });
    }
    /**
     * 读取 QQ 机器人高级配置，不返回密钥
     * @returns OpenClawQQCredentialsOut Successful Response
     * @throws ApiError
     */
    public static getCredentialsApiSettingOpenclawQqCredentialsGetPost(): CancelablePromise<OpenClawQQCredentialsOut> {
        return __request(OpenAPI, {
            method: 'POST',
            url: '/api/setting/openclaw-qq/credentials/get',
        });
    }
    /**
     * 验证并保存 QQ 机器人手动凭据
     * @param requestBody
     * @returns OutBase Successful Response
     * @throws ApiError
     */
    public static setCredentialsApiSettingOpenclawQqCredentialsSetPost(
        requestBody: OpenClawQQCredentialsIn,
    ): CancelablePromise<OutBase> {
        return __request(OpenAPI, {
            method: 'POST',
            url: '/api/setting/openclaw-qq/credentials/set',
            body: requestBody,
            mediaType: 'application/json',
            errors: {
                422: `Validation Error`,
            },
        });
    }
}
