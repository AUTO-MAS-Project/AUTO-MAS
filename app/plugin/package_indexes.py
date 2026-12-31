"""独立运行与发行验收共用的只读兜底目录。"""

OFFICIAL_MIRROR = "https://pypi.org/simple/"
DEFAULT_MIRRORS = {
    OFFICIAL_MIRROR: "pypi",
    "https://mirrors.aliyun.com/pypi/simple/": "aliyun",
    "https://pypi.tuna.tsinghua.edu.cn/simple/": "tsinghua",
    "https://mirrors.cloud.tencent.com/pypi/simple/": "tencent",
    "https://pypi.mirrors.ustc.edu.cn/simple/": "ustc",
    "https://mirrors.huaweicloud.com/repository/pypi/simple/": "huawei",
}


def source_candidates() -> list[str]:
    """无 Runtime 策略时从官方源起步，验收脚本也使用这个固定顺序。"""
    return list(DEFAULT_MIRRORS)
