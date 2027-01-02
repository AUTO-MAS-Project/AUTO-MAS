/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { ClickImageIn } from '../models/ClickImageIn';
import type { ClickOut } from '../models/ClickOut';
import type { ClickTextIn } from '../models/ClickTextIn';
import type { CountdownFinishIn } from '../models/CountdownFinishIn';
import type { DispatchIn } from '../models/DispatchIn';
import type { GameBatchIn } from '../models/GameBatchIn';
import type { GameCreateIn } from '../models/GameCreateIn';
import type { GameGetOut } from '../models/GameGetOut';
import type { GameIdIn } from '../models/GameIdIn';
import type { GameSearchOut } from '../models/GameSearchOut';
import type { GameSettingsOut } from '../models/GameSettingsOut';
import type { OutBase } from '../models/OutBase';
import type { PatternDebugIn } from '../models/PatternDebugIn';
import type { PatternDebugOut } from '../models/PatternDebugOut';
import type { PluginCatalogRefreshIn } from '../models/PluginCatalogRefreshIn';
import type { PowerIn } from '../models/PowerIn';
import type { ShareAppearanceUploadIn } from '../models/ShareAppearanceUploadIn';
import type { ShareAppearanceUploadOut } from '../models/ShareAppearanceUploadOut';
import type { ShareAuthStatusOut } from '../models/ShareAuthStatusOut';
import type { ShareFileDescriptionIn } from '../models/ShareFileDescriptionIn';
import type { ShareFileDescriptionOut } from '../models/ShareFileDescriptionOut';
import type { TaskCreateIn } from '../models/TaskCreateIn';
import type { TaskCreateOut } from '../models/TaskCreateOut';
import type { WebhookTestIn } from '../models/WebhookTestIn';
import type { CancelablePromise } from '../core/CancelablePromise';
import { OpenAPI } from '../core/OpenAPI';
import { request as __request } from '../core/request';
export class ActionService {
    /**
     * 从索引全量刷新目录并写入配置（读列表请再调 get）
     * 请求插件管理器重新拉取市场目录，将刷新结果转换为统一接口响应。
     * @param locale
     * @param requestBody
     * @returns OutBase Successful Response
     * @throws ApiError
     */
    public static refreshPluginCatalogApiPluginCatalogRefreshPost(
        locale: 'zh-CN' | 'zh-TW' | 'en-US' | 'ja-JP' | 'de-DE' | 'sv-SE' = 'zh-CN',
        requestBody?: PluginCatalogRefreshIn,
    ): CancelablePromise<OutBase> {
        return __request(OpenAPI, {
            method: 'POST',
            url: '/api/plugin_catalog/refresh',
            query: {
                'locale': locale,
            },
            body: requestBody,
            mediaType: 'application/json',
            errors: {
                422: `Validation Error`,
            },
        });
    }
    /**
     * 确认通知
     * @returns OutBase Successful Response
     * @throws ApiError
     */
    public static confirmNoticeApiInfoNoticeConfirmPost(): CancelablePromise<OutBase> {
        return __request(OpenAPI, {
            method: 'POST',
            url: '/api/info/notice/confirm',
        });
    }
    /**
     * Create Game
     * @param requestBody
     * @returns GameGetOut Successful Response
     * @throws ApiError
     */
    public static createGameApiGamesCreatePost(
        requestBody: GameCreateIn,
    ): CancelablePromise<GameGetOut> {
        return __request(OpenAPI, {
            method: 'POST',
            url: '/api/games/create',
            body: requestBody,
            mediaType: 'application/json',
            errors: {
                422: `Validation Error`,
            },
        });
    }
    /**
     * Search Games
     * @returns GameSearchOut Successful Response
     * @throws ApiError
     */
    public static searchGamesApiGamesSearchPost(): CancelablePromise<GameSearchOut> {
        return __request(OpenAPI, {
            method: 'POST',
            url: '/api/games/search',
        });
    }
    /**
     * Import Game
     * @param requestBody
     * @returns GameGetOut Successful Response
     * @throws ApiError
     */
    public static importGameApiGamesImportPost(
        requestBody: GameIdIn,
    ): CancelablePromise<GameGetOut> {
        return __request(OpenAPI, {
            method: 'POST',
            url: '/api/games/import',
            body: requestBody,
            mediaType: 'application/json',
            errors: {
                422: `Validation Error`,
            },
        });
    }
    /**
     * Apply Stable Mode
     * @param requestBody
     * @returns GameSettingsOut Successful Response
     * @throws ApiError
     */
    public static applyStableModeApiGamesStableModeApplyPost(
        requestBody: GameBatchIn,
    ): CancelablePromise<GameSettingsOut> {
        return __request(OpenAPI, {
            method: 'POST',
            url: '/api/games/stable-mode/apply',
            body: requestBody,
            mediaType: 'application/json',
            errors: {
                422: `Validation Error`,
            },
        });
    }
    /**
     * Capture Baselines
     * @param requestBody
     * @returns GameSettingsOut Successful Response
     * @throws ApiError
     */
    public static captureBaselinesApiGamesGuardCapturePost(
        requestBody: GameBatchIn,
    ): CancelablePromise<GameSettingsOut> {
        return __request(OpenAPI, {
            method: 'POST',
            url: '/api/games/guard/capture',
            body: requestBody,
            mediaType: 'application/json',
            errors: {
                422: `Validation Error`,
            },
        });
    }
    /**
     * 添加任务
     * @param requestBody
     * @returns TaskCreateOut Successful Response
     * @throws ApiError
     */
    public static addTaskApiDispatchStartPost(
        requestBody: TaskCreateIn,
    ): CancelablePromise<TaskCreateOut> {
        return __request(OpenAPI, {
            method: 'POST',
            url: '/api/dispatch/start',
            body: requestBody,
            mediaType: 'application/json',
            errors: {
                422: `Validation Error`,
            },
        });
    }
    /**
     * 立即结束本轮自动启动倒计时
     * @param requestBody
     * @returns OutBase Successful Response
     * @throws ApiError
     */
    public static finishCountdownApiDispatchCountdownFinishPost(
        requestBody: CountdownFinishIn,
    ): CancelablePromise<OutBase> {
        return __request(OpenAPI, {
            method: 'POST',
            url: '/api/dispatch/countdown/finish',
            body: requestBody,
            mediaType: 'application/json',
            errors: {
                422: `Validation Error`,
            },
        });
    }
    /**
     * 中止任务
     * @param requestBody
     * @returns OutBase Successful Response
     * @throws ApiError
     */
    public static stopTaskApiDispatchStopPost(
        requestBody: DispatchIn,
    ): CancelablePromise<OutBase> {
        return __request(OpenAPI, {
            method: 'POST',
            url: '/api/dispatch/stop',
            body: requestBody,
            mediaType: 'application/json',
            errors: {
                422: `Validation Error`,
            },
        });
    }
    /**
     * 设置电源标志
     * @param requestBody
     * @returns OutBase Successful Response
     * @throws ApiError
     */
    public static setPowerApiDispatchSetPowerPost(
        requestBody: PowerIn,
    ): CancelablePromise<OutBase> {
        return __request(OpenAPI, {
            method: 'POST',
            url: '/api/dispatch/set/power',
            body: requestBody,
            mediaType: 'application/json',
            errors: {
                422: `Validation Error`,
            },
        });
    }
    /**
     * 取消电源任务
     * @returns OutBase Successful Response
     * @throws ApiError
     */
    public static cancelPowerTaskApiDispatchCancelPowerPost(): CancelablePromise<OutBase> {
        return __request(OpenAPI, {
            method: 'POST',
            url: '/api/dispatch/cancel/power',
        });
    }
    /**
     * 测试通知
     * 测试通知
     * @returns OutBase Successful Response
     * @throws ApiError
     */
    public static testNotifyApiSettingTestNotifyPost(): CancelablePromise<OutBase> {
        return __request(OpenAPI, {
            method: 'POST',
            url: '/api/setting/test_notify',
        });
    }
    /**
     * 调试日志模式
     * 调试单条日志模式配置，返回逐行/逐窗口匹配结果
     *
     * 前端调试弹窗调用此接口，由后端统一执行模式匹配，
     * 确保调试结果与实际推送日志采集逻辑完全一致。
     * @param requestBody
     * @returns PatternDebugOut Successful Response
     * @throws ApiError
     */
    public static debugPatternApiApiSettingDebugPatternPost(
        requestBody: PatternDebugIn,
    ): CancelablePromise<PatternDebugOut> {
        return __request(OpenAPI, {
            method: 'POST',
            url: '/api/setting/debug_pattern',
            body: requestBody,
            mediaType: 'application/json',
            errors: {
                422: `Validation Error`,
            },
        });
    }
    /**
     * 测试Webhook配置
     * 测试自定义Webhook
     * @param requestBody
     * @returns OutBase Successful Response
     * @throws ApiError
     */
    public static testWebhookApiSettingWebhookTestPost(
        requestBody: WebhookTestIn,
    ): CancelablePromise<OutBase> {
        return __request(OpenAPI, {
            method: 'POST',
            url: '/api/setting/webhook/test',
            body: requestBody,
            mediaType: 'application/json',
            errors: {
                422: `Validation Error`,
            },
        });
    }
    /**
     * 发起AUTO-MAS 数据中心浏览器授权
     * @returns ShareAuthStatusOut Successful Response
     * @throws ApiError
     */
    public static startShareAuthApiShareAuthStartPost(): CancelablePromise<ShareAuthStatusOut> {
        return __request(OpenAPI, {
            method: 'POST',
            url: '/api/share/auth/start',
        });
    }
    /**
     * 退出本机数据中心账号
     * @returns ShareAuthStatusOut Successful Response
     * @throws ApiError
     */
    public static logoutShareAuthApiShareAuthLogoutPost(): CancelablePromise<ShareAuthStatusOut> {
        return __request(OpenAPI, {
            method: 'POST',
            url: '/api/share/auth/logout',
        });
    }
    /**
     * 取消等待中的AUTO-MAS 数据中心授权
     * @returns ShareAuthStatusOut Successful Response
     * @throws ApiError
     */
    public static cancelShareAuthApiShareAuthCancelPost(): CancelablePromise<ShareAuthStatusOut> {
        return __request(OpenAPI, {
            method: 'POST',
            url: '/api/share/auth/cancel',
        });
    }
    /**
     * 上传外观包到AUTO-MAS 数据中心
     * @param requestBody
     * @returns ShareAppearanceUploadOut Successful Response
     * @throws ApiError
     */
    public static uploadShareAppearanceApiShareAppearanceUploadPost(
        requestBody: ShareAppearanceUploadIn,
    ): CancelablePromise<ShareAppearanceUploadOut> {
        return __request(OpenAPI, {
            method: 'POST',
            url: '/api/share/appearance/upload',
            body: requestBody,
            mediaType: 'application/json',
            errors: {
                422: `Validation Error`,
            },
        });
    }
    /**
     * 修改自己共享的资源描述
     * @param requestBody
     * @returns ShareFileDescriptionOut Successful Response
     * @throws ApiError
     */
    public static updateMyShareFileDescriptionApiShareFilesDescriptionPost(
        requestBody: ShareFileDescriptionIn,
    ): CancelablePromise<ShareFileDescriptionOut> {
        return __request(OpenAPI, {
            method: 'POST',
            url: '/api/share/files/description',
            body: requestBody,
            mediaType: 'application/json',
            errors: {
                422: `Validation Error`,
            },
        });
    }
    /**
     * 点击指定图像位置
     * 截图、查找并点击与图像一致的位置
     *
     * Args:
     * params: 点击图像参数
     * - window_title: 窗口标题关键字
     * - image_path: 要查找并点击的图片路径
     * - interval: 截图间隔时间（秒），默认为 0
     * - retry_times: 重复截图次数，默认为 1
     * - threshold: 图像匹配阈值，范围 0-1，默认 0.8
     *
     * Returns:
     * ClickOut: 包含点击结果和尝试次数
     * @param requestBody
     * @returns ClickOut Successful Response
     * @throws ApiError
     */
    public static clickImageApiOcrClickImagePost(
        requestBody: ClickImageIn,
    ): CancelablePromise<ClickOut> {
        return __request(OpenAPI, {
            method: 'POST',
            url: '/api/ocr/click/image',
            body: requestBody,
            mediaType: 'application/json',
            errors: {
                422: `Validation Error`,
            },
        });
    }
    /**
     * 点击指定文字位置
     * 截图、OCR识别并点击与文字一致的位置
     *
     * Args:
     * params: 点击文字参数
     * - window_title: 窗口标题关键字
     * - text: 要查找并点击的文字内容
     * - interval: 截图间隔时间（秒），默认为 0
     * - retry_times: 重复截图次数，默认为 1
     *
     * Returns:
     * ClickOut: 包含点击结果和尝试次数
     * @param requestBody
     * @returns ClickOut Successful Response
     * @throws ApiError
     */
    public static clickTextApiOcrClickTextPost(
        requestBody: ClickTextIn,
    ): CancelablePromise<ClickOut> {
        return __request(OpenAPI, {
            method: 'POST',
            url: '/api/ocr/click/text',
            body: requestBody,
            mediaType: 'application/json',
            errors: {
                422: `Validation Error`,
            },
        });
    }
}
