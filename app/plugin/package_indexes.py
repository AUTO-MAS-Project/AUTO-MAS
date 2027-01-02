"""只读索引策略。托管时由 Runtime 指定顺序，独立运行与发行验收共用静态目录。"""

import os
from ipaddress import IPv6Address, ip_address
from urllib.parse import urlsplit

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


def index_candidates() -> list[str]:
    """求解和元数据查询只访问 HTTPS 上游。显式空串表示离线。"""
    policy = os.environ.get("AUTO_MAS_MIRROR_PACKAGE_INDEX")
    if policy is None:
        return source_candidates()
    sources: list[str] = []
    for value in policy.split(";"):
        url = value.strip().rstrip("/") + "/"
        try:
            parsed = urlsplit(url)
            host = (parsed.hostname or "").rstrip(".")
            if parsed.scheme != "https" or not host or parsed.port == 0:
                continue
        except ValueError:
            continue
        if (
            parsed.username is not None
            or parsed.query
            or parsed.fragment
            or "\\" in url
            or any(c.isspace() for c in url)
            or host == "localhost"
            or host.endswith(".localhost")
        ):
            continue
        # 即使配置为 HTTPS，也不把求解交给可能内部切源的本地中继。
        try:
            address = ip_address(host)
        except ValueError:
            pass  # 域名
        else:
            if isinstance(address, IPv6Address) and address.ipv4_mapped:
                address = address.ipv4_mapped
            if address.is_loopback:
                continue
        # 只规范化协议和主机，保留 IPv6 方括号、显式端口和大小写敏感的路径。
        url = parsed._replace(netloc=parsed.netloc.lower()).geturl()
        if url not in sources:
            sources.append(url)
    return sources
