"""读取有声明、非秘密的配置值；这里不决定哪个业务接收该值。"""

from typing import Any, get_args, get_origin

from pydantic import SecretBytes, SecretStr
from pydantic.fields import FieldInfo

from .encrypted import is_encrypted_model_field
from .hints import UiHintMarker, UiVisibility
from .ref import is_reactive_model_field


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


def can_project_field(field: FieldInfo) -> bool:
    return not (
        field.exclude
        or _has_opaque_type(field.annotation)
        or is_secret_field(field)
        or is_reactive_model_field(field)
    )
