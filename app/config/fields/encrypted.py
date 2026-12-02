"""加密字段：``encrypted()`` marker + ``EncryptedValue`` 存储类型。

声明格式与一般字段一致，仅在 ``Annotated`` 末位追加 ``encrypted()``::

    token: Annotated[str, encrypted()] = ""
    api_key: Annotated[str, AfterValidator(strip), encrypted()] = ""

内存常态为 ``EncryptedValue``（密文）；读路径 unwrap 为明文 ``str``；
落盘（``audience=persist``）导出密文，API 与迁移备份（``api`` / ``export``）导出明文。
"""

from __future__ import annotations

import sys
from dataclasses import dataclass

from pydantic import GetCoreSchemaHandler
from pydantic.fields import FieldInfo
from pydantic_core import core_schema

from app.utils import dpapi_decrypt, dpapi_encrypt, looks_like_dpapi_blob
from app.utils.common.secret_format import (
    SecretUnavailableError,
    decode_macos_secret,
    is_macos_secret,
)

from ..core.node import ExportContext

ENCRYPTED_PREFIX = "DPAPI:"
"""加密密文落盘前缀。"""


class EncryptedValue:
    """内存常态为密文的加密值；读路径 unwrap 为 ``str``。"""

    __slots__ = ("_cipher",)

    def __init__(self, cipher: str = "") -> None:
        self._cipher = cipher

    @classmethod
    def from_string(cls, value: str) -> "EncryptedValue":
        """保留两种平台密文，在当前平台加密新输入。"""
        if value == "":
            return cls("")
        if value.startswith(ENCRYPTED_PREFIX) or is_macos_secret(value):
            return cls(value)
        if looks_like_dpapi_blob(value):
            return cls(ENCRYPTED_PREFIX + value)
        encrypted = dpapi_encrypt(value)
        return cls(
            encrypted if is_macos_secret(encrypted) else ENCRYPTED_PREFIX + encrypted
        )

    # ── 访问 ──
    def plaintext(self, *, fallback: str | None = None) -> str:
        try:
            return self._decrypt()
        except SecretUnavailableError:
            # 业务读取遵循原有的空凭据路径，持久化仍保留密文。
            return "" if fallback is None else fallback
        except ValueError:
            if fallback is not None:
                return fallback
            raise

    def _decrypt(self) -> str:
        if self._cipher == "":
            return ""
        if is_macos_secret(self._cipher):
            if sys.platform != "darwin":
                decode_macos_secret(self._cipher)
                raise SecretUnavailableError(
                    "无法解密来自 macOS 的凭据，请在原设备导出或重新填写该字段。"
                )
            return dpapi_decrypt(self._cipher)
        payload = self._cipher.removeprefix(ENCRYPTED_PREFIX)
        if sys.platform == "darwin":
            return dpapi_decrypt(payload)
        try:
            return dpapi_decrypt(payload)
        except Exception:
            return self._cipher

    def ciphertext(self) -> str:
        return self._cipher

    def __eq__(self, other: object) -> bool:
        if isinstance(other, EncryptedValue):
            return self._cipher == other._cipher or self.plaintext(
                fallback=self._cipher
            ) == other.plaintext(fallback=other._cipher)
        if isinstance(other, str):
            return self.plaintext(fallback=self._cipher) == other
        return NotImplemented

    def __hash__(self) -> int:  # pragma: no cover
        return hash(self.plaintext(fallback=self._cipher))

    def __repr__(self) -> str:
        return "EncryptedValue(***)"


def _parse_encrypted(value: object) -> EncryptedValue:
    if isinstance(value, EncryptedValue):
        return value
    if isinstance(value, str):
        return EncryptedValue.from_string(value)
    raise TypeError(f"加密字段仅接受 str / EncryptedValue, 收到 {type(value).__name__}")


def _dump_encrypted(value: EncryptedValue, info: object) -> str:
    # mode=python 与 audience 正交：仍导出字符串；明文/密文仍看 audience
    ctx = getattr(info, "context", None)
    audience = ctx.audience if isinstance(ctx, ExportContext) else None
    if isinstance(ctx, dict):
        audience = ctx.get("audience")
    if audience == "export":
        return value._decrypt()
    if audience == "api":
        return value.plaintext()
    return value.ciphertext()


@dataclass(frozen=True)
class EncryptedMarker:
    """``Annotated[str, …, encrypted()]`` 的末位 marker。

    仅注册 ``encrypt → EncryptedValue`` 的末 step 与序列化器，
    不吞并同字段上的 ``AfterValidator``。
    """

    def __get_pydantic_core_schema__(
        self, source: object, handler: GetCoreSchemaHandler
    ) -> core_schema.CoreSchema:
        inner = handler(source)  # str + 先前的 AfterValidator 链
        return core_schema.no_info_after_validator_function(
            _parse_encrypted,
            core_schema.union_schema(
                [core_schema.is_instance_schema(EncryptedValue), inner]
            ),
            serialization=core_schema.plain_serializer_function_ser_schema(
                _dump_encrypted, info_arg=True, return_schema=core_schema.str_schema()
            ),
        )


def encrypted() -> EncryptedMarker:
    """生成加密字段 marker，须置于 ``Annotated`` 元组末位。"""
    return EncryptedMarker()


def is_encrypted_model_field(field: FieldInfo) -> bool:
    """判断 pydantic ``FieldInfo`` 是否为加密字段。"""
    return any(isinstance(m, EncryptedMarker) for m in getattr(field, "metadata", ()))
