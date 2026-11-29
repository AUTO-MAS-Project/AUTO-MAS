"""v5.10.0-beta.1 后端和独立密钥工具共用的限时指纹。"""

import hashlib
from base64 import urlsafe_b64encode
from datetime import datetime, timedelta, timezone

BEIJING_TIMEZONE = timezone(timedelta(hours=8))
TEMPORARY_ACCESS_END = datetime(2026, 12, 10, tzinfo=BEIJING_TIMEZONE)
_CODE_LIFETIME = timedelta(minutes=30)
_SHARED_CONTEXT = (
    hashlib.sha256(b"auto-mas:mystery:v5.10.0-beta.1:temporary-device").hexdigest(),
    hashlib.sha256(b"auto-mas:mystery:v5.10.0-beta.1:temporary-backend").hexdigest(),
)


def get_temporary_access_context(now: datetime) -> tuple[str, str] | None:
    """在截止时间前返回共用指纹。"""
    return _SHARED_CONTEXT if now < TEMPORARY_ACCESS_END else None


def issue_temporary_access_code(now: datetime) -> tuple[str, datetime] | None:
    """生成旧客户端可校验的短密钥和它的实际失效时间。"""
    context = get_temporary_access_context(now)
    if context is None:
        return None

    device_hash, backend_hash = context
    # 末段复用最后一个能在截止时恰好失效的签发秒，兼容旧客户端固定的 30 分钟校验。
    issued_at = int(min(now, TEMPORARY_ACCESS_END - _CODE_LIFETIME).timestamp())
    source = f"mystery-v1|{device_hash}|{backend_hash}|{issued_at}"
    digest = hashlib.sha256(source.encode("utf-8")).digest()
    code = urlsafe_b64encode(digest[:6]).decode("ascii")
    return code, datetime.fromtimestamp(issued_at, BEIJING_TIMEZONE) + _CODE_LIFETIME
