"""字段保密与不透明类型声明原语；具体访问权限由 task_fields 统一计算。"""

from typing import Any, get_args, get_origin

from pydantic import SecretBytes, SecretStr
from pydantic.fields import FieldInfo

from .encrypted import is_encrypted_model_field
from .hints import UiHintMarker, UiVisibility


def _is_secret_type(annotation: object) -> bool:
    if isinstance(annotation, type) and issubclass(
        annotation, (SecretStr, SecretBytes)
    ):
        return True
    return any(_is_secret_type(arg) for arg in get_args(annotation))


def is_secret_field(field_info: FieldInfo) -> bool:
    if is_encrypted_model_field(field_info):
        return True
    if _is_secret_type(getattr(field_info, "annotation", None)):
        return True
    return any(
        isinstance(meta, UiHintMarker)
        and (meta.secret or meta.visibility == UiVisibility.MASKED)
        for meta in getattr(field_info, "metadata", ())
    )


def _has_opaque_type(annotation) -> bool:
    return (
        annotation is Any
        or annotation is object
        or (annotation in (dict, list, tuple, set, frozenset))
        or (
            get_origin(annotation) is not None
            and any(_has_opaque_type(arg) for arg in get_args(annotation))
        )
    )
