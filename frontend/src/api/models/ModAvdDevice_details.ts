/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
export type ModAvdDevice_details = {
    /**
     * 内存 MB
     */
    memoryMb?: (number | null);
    /**
     * CPU 核数
     */
    cpu?: (number | null);
    /**
     * 帧率
     */
    fps?: (number | null);
    /**
     * 数据分区 GB
     */
    dataPartitionGb?: (number | null);
    /**
     * 已初始化
     */
    initialized?: (boolean | null);
    /**
     * 启动器
     */
    launcher?: (string | null);
    /**
     * 渲染器
     */
    renderer?: (string | null);
    /**
     * 软件渲染
     */
    softwareRenderer?: (boolean | null);
    /**
     * 控制台端口
     */
    consolePort?: (number | null);
    /**
     * ADB 端口
     */
    adbPort?: (number | null);
    /**
     * gRPC 端口
     */
    grpcPort?: (number | null);
};

