"""旧插件安装器的内置源。候选求解只用它识别历史偏好，测速和轮换由 Runtime 管理。"""

OFFICIAL_MIRROR = "https://pypi.org/simple/"
DEFAULT_MIRRORS = {
    "https://mirrors.cloud.tencent.com/pypi/simple/": "tencent",
    "https://mirrors.huaweicloud.com/repository/pypi/simple/": "huawei",
    "https://mirrors.aliyun.com/pypi/simple/": "aliyun",
    "https://pypi.tuna.tsinghua.edu.cn/simple/": "tsinghua",
    "https://pypi.mirrors.ustc.edu.cn/simple/": "ustc",
    OFFICIAL_MIRROR: "pypi",
}
