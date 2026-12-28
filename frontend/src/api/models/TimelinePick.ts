/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
export type TimelinePick = {
    /**
     * 队列项 ID；不走队列时是托管 ID
     */
    id: string;
    /**
     * 只跑哪几个账号，空的照队列项选的；没选过、不走队列的是全部
     */
    users: Array<string>;
};
