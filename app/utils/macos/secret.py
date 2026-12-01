"""用当前用户的钥匙串保管资料目录的密钥，配置文件保存 AES-GCM 密文。"""

import base64
import ctypes
import hashlib
import os
from functools import cache
from pathlib import Path

from app.utils.common.secret_format import (
    MACOS_NONCE_SIZE,
    MACOS_SECRET_PREFIX,
    MACOS_TAG_SIZE,
    decode_macos_secret,
)
from app.utils.common.secret_format import (
    looks_like_dpapi_blob as looks_like_dpapi_blob,
)

_SERVICE = b"top.auto-mas.frontend.profile-key.v1"
_KEY_SIZE = 32
_NOT_FOUND = -25300
_DUPLICATE = -25299


class KeychainError(RuntimeError):
    """系统返回的状态码不包含密钥或用户输入。"""


@cache
def _security():
    api = ctypes.CDLL("/System/Library/Frameworks/Security.framework/Security")
    pointer = ctypes.c_void_p
    length = ctypes.c_uint32
    identity = [pointer, length, ctypes.c_char_p, length, ctypes.c_char_p]
    api.SecKeychainFindGenericPassword.argtypes = [
        *identity,
        ctypes.POINTER(length),
        ctypes.POINTER(pointer),
        pointer,
    ]
    api.SecKeychainAddGenericPassword.argtypes = [*identity, length, pointer, pointer]
    api.SecKeychainItemFreeContent.argtypes = [pointer, pointer]
    return api


def _profile_key(account: str, *, create: bool, keychain=None) -> bytes:
    api = _security()
    encoded = account.encode("ascii")
    identity = (keychain, len(_SERVICE), _SERVICE, len(encoded), encoded)
    length = ctypes.c_uint32()
    buffer = ctypes.c_void_p()
    status = api.SecKeychainFindGenericPassword(
        *identity, ctypes.byref(length), ctypes.byref(buffer), None
    )
    if status == 0:
        try:
            if length.value != _KEY_SIZE:
                raise KeychainError("钥匙串中的 AUTO-MAS 密钥长度无效")
            return ctypes.string_at(buffer, length.value)
        finally:
            api.SecKeychainItemFreeContent(None, buffer)
    if status == _NOT_FOUND and create:
        key = os.urandom(_KEY_SIZE)
        status = api.SecKeychainAddGenericPassword(*identity, len(key), key, None)
        if status == 0:
            return key
        if status == _DUPLICATE:
            # 两个初次写入的进程竞争时，使用已经入库的密钥。
            return _profile_key(account, create=False, keychain=keychain)
    raise KeychainError(f"无法访问 AUTO-MAS 钥匙串密钥（OSStatus {status}）")


def dpapi_encrypt(
    note: str, description: str | None = None, entropy: bytes | None = None
) -> str:
    if not note:
        return ""
    from Crypto.Cipher import AES

    # 密文中记录原密钥标识，移动或恢复资料目录后同一用户仍能还原旧字段。
    account = hashlib.sha256(os.fsencode(Path.cwd().resolve())).hexdigest()
    nonce = os.urandom(MACOS_NONCE_SIZE)
    cipher = AES.new(_profile_key(account, create=True), AES.MODE_GCM, nonce=nonce)
    cipher.update(entropy or b"")
    data, tag = cipher.encrypt_and_digest(note.encode("utf-8"))
    payload = base64.b64encode(nonce + tag + data).decode("ascii")
    return f"{MACOS_SECRET_PREFIX}{account}:{payload}"


def dpapi_decrypt(note: str, entropy: bytes | None = None) -> str:
    if not note:
        return ""
    from Crypto.Cipher import AES

    if not note.startswith(MACOS_SECRET_PREFIX):
        if looks_like_dpapi_blob(note):
            raise KeychainError("当前钥匙串无法解密 Windows DPAPI 凭据")
        raise ValueError("当前钥匙串无法解密其他平台的密文")
    account, payload = decode_macos_secret(note)
    boundary = MACOS_NONCE_SIZE + MACOS_TAG_SIZE
    cipher = AES.new(
        _profile_key(account, create=False),
        AES.MODE_GCM,
        nonce=payload[:MACOS_NONCE_SIZE],
    )
    cipher.update(entropy or b"")
    return cipher.decrypt_and_verify(
        payload[boundary:], payload[MACOS_NONCE_SIZE:boundary]
    ).decode("utf-8")


def supports_secret_storage() -> bool:
    # 真正写入时才向钥匙串请求权限。用户拒绝或钥匙串锁定时返回 KeychainError。
    return True


def is_secret_storage_error(error: BaseException) -> bool:
    # 配置字段将底层错误作为显式原因保留；损坏的密文仍然需要报告。
    return isinstance(error, KeychainError) or isinstance(
        error.__cause__, KeychainError
    )
