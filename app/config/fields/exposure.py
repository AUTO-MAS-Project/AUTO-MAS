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


def _declared_data_container(annotation: object) -> bool:
    """有声明的动态字典和列表只作输入。裸 Any 及未声明键域的映射仍被隔离。"""
    from types import UnionType
    from typing import Union

    origin, args = get_origin(annotation), get_args(annotation)
    if origin in (UnionType, Union):
        return all(
            arg in (type(None), str, int, float, bool, bytes)
            or _declared_data_container(arg)
            for arg in args
        )
    if origin is dict and len(args) == 2 and args[0] in (str, int, str | int):
        child = args[1]
    elif origin is list and len(args) == 1:
        child = args[0]
    else:
        return False
    return child is Any or _declared_data_container(child)


def can_project_field(field: FieldInfo, *, data_input: bool = False) -> bool:
    return not (
        field.exclude
        or (
            _has_opaque_type(field.annotation)
            and not (data_input and _declared_data_container(field.annotation))
        )
        or is_secret_field(field)
        or is_reactive_model_field(field)
    )
