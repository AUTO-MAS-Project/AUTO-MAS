/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
export type PromptReply = {
    id: string;
    action: PromptReply.action;
    password?: (string | null);
    authMode?: ('password' | 'credssp' | 'passwordless' | null);
    approveCredssp?: boolean;
};
export namespace PromptReply {
    export enum action {
        CANCEL = 'cancel',
        LOGIN = 'login',
        TAKEOVER = 'takeover',
    }
}

