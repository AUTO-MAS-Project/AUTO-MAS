"""内置包索引源与候选顺序。测速和轮换由 Runtime 管理。"""

OFFICIAL_MIRROR = "https://pypi.org/simple/"
DEFAULT_MIRRORS = {
    "https://mirrors.cloud.tencent.com/pypi/simple/": "tencent",
    "https://mirrors.huaweicloud.com/repository/pypi/simple/": "huawei",
    "https://mirrors.aliyun.com/pypi/simple/": "aliyun",
    "https://pypi.tuna.tsinghua.edu.cn/simple/": "tsinghua",
    "https://pypi.mirrors.ustc.edu.cn/simple/": "ustc",
    OFFICIAL_MIRROR: "pypi",
}


def candidates() -> list[str]:
    """当前候选 ``--index-url``；已验证成功的镜像置顶且无重复。

    官方 PyPI 跨境解析可能耗时一分多钟，只作为所有镜像都失败后的最后兜底；
    即使旧配置把它记为 preferred_mirror，也不会再被优先尝试。
    """
    from app.core.config import Config

    mirrors = tuple(DEFAULT_MIRRORS)
    preferred = Config.setting.uv.preferred_mirror or mirrors[0]
    ordered = list(dict.fromkeys([preferred, *mirrors]))
    official = OFFICIAL_MIRROR.rstrip("/")
    ordered = [url for url in ordered if url.rstrip("/") != official]
    if any(url.rstrip("/") == official for url in mirrors):
        ordered.append(OFFICIAL_MIRROR)
    return ordered
