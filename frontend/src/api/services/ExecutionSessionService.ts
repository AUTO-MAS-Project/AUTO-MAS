/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { OutBase } from '../models/OutBase';
import type { PromptReply } from '../models/PromptReply';
import type { SessionOptionsOut } from '../models/SessionOptionsOut';
import type { TaskMode } from '../models/TaskMode';
import type { CancelablePromise } from '../core/CancelablePromise';
import { OpenAPI } from '../core/OpenAPI';
import { request as __request } from '../core/request';
export class ExecutionSessionService {
    /**
     * Execution Session Options
     * 列出稳定的会话目录并标注所选托管当前可选的通道；不连接、也不修改配置。
     * @param scope
     * @param scriptId
     * @param mode
     * @returns SessionOptionsOut Successful Response
     * @throws ApiError
     */
    public static executionSessionOptionsApiExecutionSessionOptionsGet(
        scope: 'script' | 'queue_item',
        scriptId?: (string | null),
        mode?: (TaskMode | null),
    ): CancelablePromise<SessionOptionsOut> {
        return __request(OpenAPI, {
            method: 'GET',
            url: '/api/execution-session/options',
            query: {
                'scope': scope,
                'scriptId': scriptId,
                'mode': mode,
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
