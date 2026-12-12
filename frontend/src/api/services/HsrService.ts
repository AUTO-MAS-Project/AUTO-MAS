/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { HSRCloudLoginIn } from '../models/HSRCloudLoginIn';
import type { HSRToolOut_HSRCapabilitiesData_ } from '../models/HSRToolOut_HSRCapabilitiesData_';
import type { HSRToolOut_HSRCloudLoginData_ } from '../models/HSRToolOut_HSRCloudLoginData_';
import type { HSRToolOut_HSRManagedConfigData_ } from '../models/HSRToolOut_HSRManagedConfigData_';
import type { HSRToolOut_HSRSRAProfilesData_ } from '../models/HSRToolOut_HSRSRAProfilesData_';
import type { HSRToolOut_HSRStageOptionsData_ } from '../models/HSRToolOut_HSRStageOptionsData_';
import type { HSRToolOut_HSRUpdateData_ } from '../models/HSRToolOut_HSRUpdateData_';
import type { HSRUpdateIn } from '../models/HSRUpdateIn';
import type { CancelablePromise } from '../core/CancelablePromise';
import { OpenAPI } from '../core/OpenAPI';
import { request as __request } from '../core/request';
export class HsrService {
    /**
     * 获取 HSR 体力副本动态选项
     * 按引擎返回托管的原生副本选项。userId 用于校验归属，slot 为兼容参数。
     * @param scriptId
     * @param engine
     * @param userId
     * @param slot
     * @returns HSRToolOut_HSRStageOptionsData_ Successful Response
     * @throws ApiError
     */
    public static hsrStageOptions(
        scriptId?: (string | null),
        engine: 'M7A' | 'SRA' = 'M7A',
        userId?: (string | null),
        slot: 'main' | 'eow' = 'main',
    ): CancelablePromise<HSRToolOut_HSRStageOptionsData_> {
        return __request(OpenAPI, {
            method: 'GET',
            url: '/api/plugin/hsr_adapter/tools/stage-options',
            query: {
                'scriptId': scriptId,
                'engine': engine,
                'userId': userId,
                'slot': slot,
            },
            errors: {
                422: `Validation Error`,
            },
        });
    }
    /**
     * 获取 HSR 能力快照
     * 查询指定托管的可用引擎和任务。
     * @param scriptId
     * @returns HSRToolOut_HSRCapabilitiesData_ Successful Response
     * @throws ApiError
     */
    public static hsrCapabilities(
        scriptId?: (string | null),
    ): CancelablePromise<HSRToolOut_HSRCapabilitiesData_> {
        return __request(OpenAPI, {
            method: 'GET',
            url: '/api/plugin/hsr_adapter/tools/capabilities',
            query: {
                'scriptId': scriptId,
            },
            errors: {
                422: `Validation Error`,
            },
        });
    }
    /**
     * 检查或执行 HSR 外部脚本更新
     * 默认只检查版本。指定 apply 时，检查并安装所选 M7A 或 SRA 引擎的更新。
     * @param requestBody
     * @returns HSRToolOut_HSRUpdateData_ Successful Response
     * @throws ApiError
     */
    public static hsrUpdate(
        requestBody: HSRUpdateIn,
    ): CancelablePromise<HSRToolOut_HSRUpdateData_> {
        return __request(OpenAPI, {
            method: 'POST',
            url: '/api/plugin/hsr_adapter/tools/update',
            body: requestBody,
            mediaType: 'application/json',
            errors: {
                422: `Validation Error`,
            },
        });
    }
    /**
     * 为 HSR 账号登录云·星穹铁道
     * 打开账号的云浏览器，等待用户在窗口中登录，成功后保存登录时间。
     * @param requestBody
     * @returns HSRToolOut_HSRCloudLoginData_ Successful Response
     * @throws ApiError
     */
    public static hsrCloudLogin(
        requestBody: HSRCloudLoginIn,
    ): CancelablePromise<HSRToolOut_HSRCloudLoginData_> {
        return __request(OpenAPI, {
            method: 'POST',
            url: '/api/plugin/hsr_adapter/tools/cloud-login',
            body: requestBody,
            mediaType: 'application/json',
            errors: {
                422: `Validation Error`,
            },
        });
    }
    /**
     * 获取 HSR 托管配置字段
     * 按账号配置来源读取共享或独立计划。省略 userId 时读取托管共享计划。
     * @param scriptId
     * @param userId
     * @returns HSRToolOut_HSRManagedConfigData_ Successful Response
     * @throws ApiError
     */
    public static hsrManagedConfig(
        scriptId?: (string | null),
        userId?: (string | null),
    ): CancelablePromise<HSRToolOut_HSRManagedConfigData_> {
        return __request(OpenAPI, {
            method: 'GET',
            url: '/api/plugin/hsr_adapter/tools/managed-config',
            query: {
                'scriptId': scriptId,
                'userId': userId,
            },
            errors: {
                422: `Validation Error`,
            },
        });
    }
    /**
     * 获取 HSR 可选的 SRA 配置档案
     * 列出 SRA 配置档案，标出指定托管当前生效的档案。
     * @param scriptId
     * @returns HSRToolOut_HSRSRAProfilesData_ Successful Response
     * @throws ApiError
     */
    public static hsrSraProfiles(
        scriptId?: (string | null),
    ): CancelablePromise<HSRToolOut_HSRSRAProfilesData_> {
        return __request(OpenAPI, {
            method: 'GET',
            url: '/api/plugin/hsr_adapter/tools/sra-profiles',
            query: {
                'scriptId': scriptId,
            },
            errors: {
                422: `Validation Error`,
            },
        });
    }
}
