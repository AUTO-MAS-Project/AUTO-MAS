"""识别本机与其他平台的凭据格式。"""

import base64
import re

DPAPI_PREFIX = "DPAPI:"
MACOS_SECRET_PREFIX = "MACOS-KEYCHAIN-V1:"
MACOS_NONCE_SIZE = 12
MACOS_TAG_SIZE = 16


class SecretUnavailableError(ValueError):
    """凭据所属的系统密钥在当前环境中无法使用，原密文仍应保留。"""


class ForeignSecretError(SecretUnavailableError):
    """有效的密文属于其他平台，需要在原设备导出或在本机重填。"""


def decode_macos_secret(value: str) -> tuple[str, bytes]:
    account, _, encoded = value.removeprefix(MACOS_SECRET_PREFIX).partition(":")
    if re.fullmatch(r"[0-9a-f]{64}", account) is None:
        raise ValueError("无效的 AUTO-MAS 密钥标识")
    payload = base64.b64decode(encoded, validate=True)
    if len(payload) <= MACOS_NONCE_SIZE + MACOS_TAG_SIZE:
        raise ValueError("AUTO-MAS 密文不完整")
    return account, payload


def is_macos_secret(value: object) -> bool:
    return isinstance(value, str) and value.startswith(MACOS_SECRET_PREFIX)


def is_stored_secret(value: object) -> bool:
    """跨平台导入时也保留本机无法解开的密文。"""
    return isinstance(value, str) and (
        value.startswith((DPAPI_PREFIX, MACOS_SECRET_PREFIX))
        or looks_like_dpapi_blob(value)
    )


_DPAPI_BLOB_PREFIX = b"\x01\x00\x00\x00" + bytes.fromhex(
    "d08c9ddf0115d1118c7a00c04fc297eb"
)


def looks_like_dpapi_blob(value: object) -> bool:
    """按结构判断一个值是否为 DPAPI 密文，不关心本机能否解开。

    同一台机器上另一个 Windows 账户写的密文，本账户解不开，但它依然是密文，
    必须原样保留；只有真正的明文才需要加密。
    """

    if not isinstance(value, str) or not value:
        return False
    try:
        blob = base64.b64decode(value, validate=True)
    except ValueError:
        return False
    return blob.startswith(_DPAPI_BLOB_PREFIX)
