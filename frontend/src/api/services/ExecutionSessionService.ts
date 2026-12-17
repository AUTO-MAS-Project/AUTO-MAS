/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { ComboBoxOut } from '../models/ComboBoxOut';
import type { OutBase } from '../models/OutBase';
import type { PromptReply } from '../models/PromptReply';
import type { CancelablePromise } from '../core/CancelablePromise';
import { OpenAPI } from '../core/OpenAPI';
import { request as __request } from '../core/request';
export class ExecutionSessionService {
    /**
     * Execution Session Options
     * 只枚举已注册的通道，不触发连接。
     * @param scope
     * @returns ComboBoxOut Successful Response
     * @throws ApiError
     */
    public static executionSessionOptionsApiExecutionSessionOptionsGet(
        scope: 'script' | 'queue_item',
    ): CancelablePromise<ComboBoxOut> {
        return __request(OpenAPI, {
            method: 'GET',
            url: '/api/execution-session/options',
            query: {
                'scope': scope,
            },
            errors: {
                422: `Validation Error`,
            },
        });
    }
    /**
     * Respond
     * @param requestBody
     * @returns OutBase Successful Response
     * @throws ApiError
     */
    public static respondApiExecutionSessionRespondPost(
        requestBody: PromptReply,
    ): CancelablePromise<OutBase> {
        return __request(OpenAPI, {
            method: 'POST',
            url: '/api/execution-session/respond',
            body: requestBody,
            mediaType: 'application/json',
            errors: {
                422: `Validation Error`,
            },
        });
    }
}
