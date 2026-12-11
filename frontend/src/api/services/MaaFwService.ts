/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { MaaFWProjectDetectIn } from '../models/MaaFWProjectDetectIn';
import type { MaaFWProjectDetectOut } from '../models/MaaFWProjectDetectOut';
import type { MaaFWShellInstanceApplyIn } from '../models/MaaFWShellInstanceApplyIn';
import type { MaaFWShellInstanceApplyOut } from '../models/MaaFWShellInstanceApplyOut';
import type { MaaFWShellInstanceImportIn } from '../models/MaaFWShellInstanceImportIn';
import type { MaaFWShellInstanceImportOut } from '../models/MaaFWShellInstanceImportOut';
import type { MaaFWShellInstancesIn } from '../models/MaaFWShellInstancesIn';
import type { MaaFWShellInstancesOut } from '../models/MaaFWShellInstancesOut';
import type { CancelablePromise } from '../core/CancelablePromise';
import { OpenAPI } from '../core/OpenAPI';
import { request as __request } from '../core/request';
export class MaaFwService {
    /**
     * 列出项目目录里外壳（MFAAvalonia / MXU / MFW-PyQt6）保存的配置实例
     * 新建托管引导最后一步用：外壳里配好的每份实例都可以导入成一个账号。只读外壳文件。
     * @param requestBody
     * @returns MaaFWShellInstancesOut Successful Response
     * @throws ApiError
     */
    public static listMaafwShellInstancesApiScriptsMaafwShellInstancesPost(
        requestBody: MaaFWShellInstancesIn,
    ): CancelablePromise<MaaFWShellInstancesOut> {
        return __request(OpenAPI, {
            method: 'POST',
            url: '/api/scripts/maafw/shell-instances',
            body: requestBody,
            mediaType: 'application/json',
            errors: {
                422: `Validation Error`,
            },
        });
    }
    /**
     * 把选中的外壳配置实例导入成用户
     * 每个实例建一个账号：账号名称取实例名，任务队列与任务选项一起导入。
     *
     * 逐个实例独立处理，失败原因与当前项目里对不上而跳过的任务 / 选项写在各项结果里。
     * @param requestBody
     * @returns MaaFWShellInstanceImportOut Successful Response
     * @throws ApiError
     */
    public static importMaafwShellInstancesApiScriptsMaafwShellInstancesImportPost(
        requestBody: MaaFWShellInstanceImportIn,
    ): CancelablePromise<MaaFWShellInstanceImportOut> {
        return __request(OpenAPI, {
            method: 'POST',
            url: '/api/scripts/maafw/shell-instances/import',
            body: requestBody,
            mediaType: 'application/json',
            errors: {
                422: `Validation Error`,
            },
        });
    }
    /**
     * 把一份外壳配置的任务队列覆盖到已有账号
     * 脚本已经建好之后又在外壳里调过队列时，把那份队列与选项再同步到某个账号。
     *
     * 与「导入成用户」共用同一套换算，所以当前项目里对不上的任务 / 选项同样会被跳过并列在结果里。
     * 覆盖的是任务队列与任务选项，账号名称不动。
     * @param requestBody
     * @returns MaaFWShellInstanceApplyOut Successful Response
     * @throws ApiError
     */
    public static applyMaafwShellInstanceApiScriptsMaafwShellInstancesApplyPost(
        requestBody: MaaFWShellInstanceApplyIn,
    ): CancelablePromise<MaaFWShellInstanceApplyOut> {
        return __request(OpenAPI, {
            method: 'POST',
            url: '/api/scripts/maafw/shell-instances/apply',
            body: requestBody,
            mediaType: 'application/json',
            errors: {
                422: `Validation Error`,
            },
        });
    }
    /**
     * 检查一个目录能不能作为 MFW 项目导入
     * 只读。和导入项目用同一个解析器、同一口径：只看所给目录本身的 interface.json /
     * interface.jsonc，不往上下层找。通用脚本编辑页用它提示「转为 MFW」。
     * @param requestBody
     * @returns MaaFWProjectDetectOut Successful Response
     * @throws ApiError
     */
    public static detectMaafwProjectApiScriptsMaafwProjectDetectPost(
        requestBody: MaaFWProjectDetectIn,
    ): CancelablePromise<MaaFWProjectDetectOut> {
        return __request(OpenAPI, {
            method: 'POST',
            url: '/api/scripts/maafw/project/detect',
            body: requestBody,
            mediaType: 'application/json',
            errors: {
                422: `Validation Error`,
            },
        });
    }
}
