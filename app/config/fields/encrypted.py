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
from app.utils import secret as platform_secret
from app.utils.common.secret_format import (
    DPAPI_PREFIX,
    ForeignSecretError,
    SecretUnavailableError,
    decode_macos_secret,
    is_macos_secret,
)

ENCRYPTED_PREFIX = DPAPI_PREFIX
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
    def plaintext(self, *, unavailable: str | None = None) -> str:
        try:
            return self._decrypt()
        except ValueError:
            # 比较与变更信号允许在显式替换损坏的旧值时提供占位值。
            if unavailable is not None:
                return unavailable
            if self._cipher.startswith(ENCRYPTED_PREFIX) and sys.platform != "darwin":
                # 历史调用方按 DPAPI 标记识别、保留本账户不能解密的旧字段。
                return self._cipher
            raise

    def _decrypt(self) -> str:
        if self._cipher == "":
            return ""
        try:
            if sys.platform != "darwin" and is_macos_secret(self._cipher):
                decode_macos_secret(self._cipher)
                raise ForeignSecretError(
                    "无法解密来自 macOS 的凭据，请在原设备导出或重新填写该字段。"
                )
            return dpapi_decrypt(self._cipher.removeprefix(ENCRYPTED_PREFIX))
        except SecretUnavailableError:
            raise
        except Exception as exc:
            if self._cipher.startswith(ENCRYPTED_PREFIX) and sys.platform != "darwin":
                if looks_like_dpapi_blob(self._cipher.removeprefix(ENCRYPTED_PREFIX)):
                    raise SecretUnavailableError(
                        "无法解密此 Windows 凭据，请在可读取凭据的原账户导出或重新填写该字段。"
                    ) from exc
                raise ValueError(
                    "Windows 凭据密文已损坏，请从备份恢复或重新填写该字段。"
                ) from exc
            if platform_secret.is_secret_storage_error(exc):
                raise SecretUnavailableError(
                    "无法解密配置凭据，请解锁钥匙串或重新填写该字段。"
                ) from exc
            if isinstance(exc, ValueError):
                raise ValueError(
                    "配置凭据密文已损坏，请从备份恢复或重新填写该字段。"
                ) from exc
            raise

    def ciphertext(self) -> str:
        return self._cipher

    def __eq__(self, other: object) -> bool:
        if isinstance(other, EncryptedValue):
            return self._cipher == other._cipher or self.plaintext(
                unavailable=self._cipher
            ) == other.plaintext(unavailable=other._cipher)
        if isinstance(other, str):
            return self.plaintext(unavailable=self._cipher) == other
        return NotImplemented

    def __hash__(self) -> int:  # pragma: no cover
        return hash(self.plaintext(unavailable=self._cipher))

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
    audience = (
        ctx.get("audience") if isinstance(ctx, dict) else getattr(ctx, "audience", None)
    )
    if audience in ("api", "export"):
        try:
            return value._decrypt()
        except SecretUnavailableError:
            if audience == "export":
                raise
            from .hints import UI_MASKED_VALUE

            return UI_MASKED_VALUE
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
