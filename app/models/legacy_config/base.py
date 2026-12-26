#   AUTO-MAS: A Multi-Script, Multi-Config Management and Automation Software
#   Copyright © 2024-2025 DLmaster361
#   Copyright © 2025 MoeSnowyFox
#   Copyright © 2025-2026 AUTO-MAS Team

#   This file is part of AUTO-MAS.

#   AUTO-MAS is free software: you can redistribute it and/or modify
#   it under the terms of the GNU Affero General Public License as
#   published by the Free Software Foundation, either version 3 of
#   the License, or (at your option) any later version.

#   AUTO-MAS is distributed in the hope that it will be useful,
#   but WITHOUT ANY WARRANTY; without even the implied warranty
#   of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See
#   the GNU Affero General Public License for more details.

#   You should have received a copy of the GNU Affero General Public License
#   along with AUTO-MAS. If not, see <https://www.gnu.org/licenses/>.

#   Contact: DLmaster_361@163.com


from __future__ import annotations

import asyncio
import json
import shutil
import uuid
from abc import ABC, abstractmethod
from contextlib import suppress
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Coroutine, Generic, Type, TypeVar

from app.utils import (
    DEFAULT_DATETIME,
    dpapi_decrypt,
    dpapi_encrypt,
    get_logger,
    looks_like_dpapi_blob,
)
from app.utils import io as _utils_io

write_file = _utils_io.write_file

logger = get_logger("配置基类")


def _load_json_file(path: Path) -> dict[str, Any]:
    """
    读取配置文件, 解析失败时保留 ``.corrupt-<时间戳>`` 副本后按空配置继续

    Args:
        path: 配置文件路径, 空文件视为空配置

    Returns:
        dict[str, Any]: 解析结果; 空文件或损坏文件返回 ``{}``
    """
    text = path.read_text(encoding="utf-8")
    if not text.strip():
        return {}
    try:
        return json.loads(text)
    except json.JSONDecodeError as e:
        corrupt_path = path.with_name(
            f"{path.name}.corrupt-{datetime.now():%Y%m%d-%H%M%S}"
        )
        shutil.copyfile(path, corrupt_path)
        logger.error(
            f"配置文件 {path} 解析失败, 已保留副本 {corrupt_path.name}, 按默认值加载: {e}"
        )
        return {}


class ValidatorBase(ABC):
    """基础配置验证器"""

    @abstractmethod
    def validate(self, value: Any) -> bool:
        """验证值是否合法"""
        pass

    @abstractmethod
    def correct(self, value: Any) -> Any:
        """修正非法值"""
        pass


class StringValidator(ValidatorBase):
    """字符串验证器"""

    def validate(self, value):
        return isinstance(value, str)

    def correct(self, value):
        return value if self.validate(value) else ""


class DateTimeValidator(ValidatorBase):
    """日期时间验证器"""

    def __init__(self, date_format: str) -> None:
        if not date_format:
            raise ValueError("日期时间格式不能为空")
        self.date_format = date_format

    def validate(self, value):
        if not isinstance(value, str):
            return False
        try:
            datetime.strptime(value, self.date_format)
            return True
        except ValueError:
            return False

    def correct(self, value):
        if not isinstance(value, str):
            return DEFAULT_DATETIME.strftime(self.date_format)
        try:
            datetime.strptime(value, self.date_format)
            return value
        except ValueError:
            return DEFAULT_DATETIME.strftime(self.date_format)


# 密文读不出来时对外给出的占位值。界面据此提示用户重新设置，
# 存量密文本身不会被它覆盖。
UNREADABLE_SECRET_PLACEHOLDER = "数据损坏, 请重新设置"


class EncryptValidator(ValidatorBase):
    """加密数据验证器"""

    def validate(self, value):
        if not isinstance(value, str):
            return False
        try:
            dpapi_decrypt(value)
            return True
        except Exception:
            return False

    def correct(self, value: Any) -> Any:
        if self.validate(value):
            return value
        logger.warning("加密配置项无法解密, 已替换为占位值, 请重新设置")
        return dpapi_encrypt(UNREADABLE_SECRET_PLACEHOLDER)


class ConfigItem:
    """配置项"""

    def __init__(
        self,
        group: str,
        name: str,
        default: Any,
        validator: ValidatorBase = StringValidator(),
        legacy_group: str | None = None,
        legacy_name: str | None = None,
    ):
        """
        Parameters
        ----------
        group: str
            配置项分组名称

        name: str
            配置项字段名称

        default: Any
            配置项默认值

        validator: ValidatorBase
            配置项验证器, 默认为 None, 表示不进行验证
        """
        self.group = group
        self.name = name
        self.value: Any = default
        self.validator = validator
        self.legacy_group_name = (
            (legacy_group or group, legacy_name or name)
            if legacy_group or legacy_name
            else None
        )

        if not self.validator.validate(self.value):
            raise ValueError(
                f"配置项 '{self.group}.{self.name}' 的默认值 '{self.value}' 不合法"
            )

    def setValue(self, value: Any) -> bool:
        """
        设置配置项值, 将自动进行验证和修正

        Parameters
        ----------
        value: Any
            要设置的值, 可以是任何合法类型

        Returns
        -------
        bool
            值是否真正发生了变化
        """

        if isinstance(self.validator, EncryptValidator):
            try:
                is_unchanged = dpapi_decrypt(self.value) == value
            except Exception:
                # 当前密文本机解不开（多为同机另一个 Windows 账户所写），
                # 无从比较。此处一律按「有变化」处理放行，否则用户想重新
                # 填一遍账号密码时会卡在这一行抛错，连覆盖都做不到。
                is_unchanged = False
        else:
            is_unchanged = self.value == value

        if is_unchanged:
            return False

        old_value = self.value

        # deepcopy new value
        try:
            self.value = deepcopy(value)
        except Exception:
            self.value = value

        if isinstance(self.validator, EncryptValidator):
            # 传进来的既可能是用户新填的明文，也可能是 load() 从配置文件读回的
            # 密文，只按结构区分：已经是密文就原样存下，本机解不开也不例外。
            # 那多半是同一台机器上另一个 Windows 账户写的，再加密一层会把它变成
            # 永远恢复不了的乱码，并随 load() 的脏标记写回配置文件。
            if not looks_like_dpapi_blob(self.value):
                self.value = dpapi_encrypt(self.value)
        elif not self.validator.validate(self.value):
            try:
                self.value = self.validator.correct(self.value)
            except Exception:
                self.value = old_value
                raise

        return self.value != old_value

    def getValue(self, if_decrypt: bool = True) -> Any:
        """
        获取配置项值
        """

        is_encrypted_item = isinstance(self.validator, EncryptValidator)

        try:
            if self.validator.validate(self.value):
                v = self.value
            elif is_encrypted_item and looks_like_dpapi_blob(self.value):
                # 结构完好但本机解不开的密文，多半属于同一台机器上的另一个
                # Windows 账户。落盘口径原样返回，否则 toDict 会比对出差异、
                # 把存量密文当脏数据覆盖掉；读取口径给占位提示，让界面提示
                # 重新设置。
                return UNREADABLE_SECRET_PLACEHOLDER if if_decrypt else self.value
            else:
                v = self.validator.correct(self.value)
        except Exception:
            v = ""

        if is_encrypted_item and if_decrypt:
            return dpapi_decrypt(v)
        return v


class ConfigBase(ABC):
    """历史迁移中单份 JSON 配置及其嵌套集合的读写基类。"""

    def __init__(self):
        self.file: Path | None = None
        self._save_methods: list[Callable[[], Coroutine[Any, Any, None]]] = []
        self._save_lock = asyncio.Lock()

        # 配置项索引
        self._config_item_index: dict[str, dict[str, ConfigItem]] = {}
        self._multiple_config_index: dict[str, MultipleConfig] = {}

    async def connect(self, path: Path):
        """
        将配置数据绑定到指定配置文件

        Parameters
        ----------
        path: Path
            配置文件路径, 必须为 JSON 文件, 如果不存在则会创建
        """

        if path.suffix != ".json":
            raise ValueError("配置文件必须是扩展名为 '.json' 的 JSON 文件")

        self.file = path

        if not self.file.exists():
            self.file.parent.mkdir(parents=True, exist_ok=True)
            write_file(self.file, {})

        data = _load_json_file(self.file)

        await self.load(data)

        await self.add_save_method(self.save)

    async def add_save_method(
        self, save_method: Callable[[], Coroutine[Any, Any, None]]
    ):
        """
        添加父配置项的保存方法

        Parameters
        ----------
        save_method: Callable[[], Coroutine[Any, Any, None]]
            保存方法
        """

        if save_method != self.save and save_method not in self._save_methods:
            self._save_methods.append(save_method)

        for sub_config in self._multiple_config_index.values():
            await sub_config.add_save_method(save_method)

    async def _run_save_methods(self):
        """执行去重后的保存方法列表。"""
        if not self._save_methods:
            return
        unique_save_methods: list[Callable[[], Coroutine[Any, Any, None]]] = []
        for save_method in self._save_methods:
            if save_method not in unique_save_methods:
                unique_save_methods.append(save_method)
        await asyncio.gather(*(save_method() for save_method in unique_save_methods))

    async def _commit_changes(self):
        """统一变更提交：本地保存一次 + 广播保存回调一次。"""
        if self.file:
            await self.save()
        await self._run_save_methods()

    async def load(self, data: dict) -> bool:
        """
        从字典加载配置数据

        这个方法会遍历字典中的配置项, 并将其设置到对应的 ConfigItem 实例中。
        如果字典中包含 "SubConfigsInfo" 键, 则会加载子配置项, 这些子配置项应该是 MultipleConfig 的实例。

        Parameters
        ----------
        data: dict
            配置数据字典

        Returns
        -------
        bool
            是否因数据规范化/纠错而产生了写入（dirty）
        """

        source_data = deepcopy(data) if isinstance(data, dict) else {}
        working_data = deepcopy(source_data)

        # 加载多配置项类型数据
        sub_configs = working_data.pop("SubConfigsInfo", {})
        if not isinstance(sub_configs, dict):
            sub_configs = {}
        for name, sub_config in self._multiple_config_index.items():
            data_for_sub_config = sub_configs.get(name)
            if isinstance(data_for_sub_config, dict):
                await sub_config.load(data_for_sub_config)

        for group, info in self._config_item_index.items():
            for name, item in info.items():
                try:
                    item.setValue(working_data[group][name])
                except Exception:
                    if item.legacy_group_name is not None:
                        with suppress(Exception):
                            item.setValue(
                                working_data[item.legacy_group_name[0]][
                                    item.legacy_group_name[1]
                                ]
                            )

        normalized_data = await self.toDict(if_decrypt=False)
        is_dirty = normalized_data != source_data

        if is_dirty:
            await self._commit_changes()

        return is_dirty

    async def toDict(
        self, if_decrypt: bool = True, regenerate_uuids: bool = False
    ) -> dict[str, Any]:
        """将配置项转换为字典"""

        data = {}

        for group, info in self._config_item_index.items():
            for name, item in info.items():
                data.setdefault(group, {})[name] = item.getValue(if_decrypt)

        for name, item in self._multiple_config_index.items():
            if not data.get("SubConfigsInfo"):
                data["SubConfigsInfo"] = {}
            data["SubConfigsInfo"][name] = await item.toDict(
                if_decrypt, regenerate_uuids
            )

        return data

    async def save(self) -> None:
        """保存配置"""

        if not self.file:
            raise ValueError("文件路径未设置, 请先调用 `connect` 方法连接配置文件")

        # 序列化与落盘整体串行, 保证连续两次保存的落盘顺序与调用顺序一致
        async with self._save_lock:
            data = await self.toDict(if_decrypt=False)
            await asyncio.to_thread(write_file, self.file, data)


T = TypeVar("T", bound="ConfigBase")


class MultipleConfig(Generic[T]):
    """按历史 instances 索引加载成员，保持 UUID、类型与顺序。"""

    def __init__(self, sub_config_type: list[Type[T]]):
        if not sub_config_type:
            raise ValueError("子配置项类型列表不能为空")

        for config_type in sub_config_type:
            if not issubclass(config_type, ConfigBase):
                raise TypeError(
                    f"配置类型 {config_type.__name__} 必须是 ConfigBase 的子类"
                )

        self.sub_config_type: dict[str, Type[T]] = {
            _.__name__: _ for _ in sub_config_type
        }
        self.file: Path | None = None
        self.order: list[uuid.UUID] = []
        self.data: dict[uuid.UUID, T] = {}
        self._save_methods: list[Callable[[], Coroutine[Any, Any, None]]] = []
        self._save_lock = asyncio.Lock()

    def __getitem__(self, key: uuid.UUID) -> T:
        """允许通过 config[uuid] 访问配置项"""
        if key not in self.data:
            raise KeyError(f"配置项 '{key}' 不存在")
        return self.data[key]

    def __contains__(self, key: uuid.UUID) -> bool:
        """允许使用 uuid in config 检查是否存在"""
        return key in self.data

    def __len__(self) -> int:
        """允许使用 len(config) 获取配置项数量"""
        return len(self.data)

    def __repr__(self) -> str:
        """更好的字符串表示"""
        return f"MultipleConfig(items={len(self.data)}, types={list(self.sub_config_type.keys())})"

    def __str__(self) -> str:
        """用户友好的字符串表示"""
        return f"MultipleConfig with {len(self.data)} items"

    async def connect(self, path: Path):
        """
        将配置文件连接到指定配置文件

        Parameters
        ----------
        path: Path
            配置文件路径, 必须为 JSON 文件, 如果不存在则会创建
        """

        if path.suffix != ".json":
            raise ValueError("配置文件必须是带有 '.json' 扩展名的 JSON 文件。")

        self.file = path

        if not self.file.exists():
            self.file.parent.mkdir(parents=True, exist_ok=True)
            write_file(self.file, {})

        data = _load_json_file(self.file)

        await self.load(data)

        await self.add_save_method(self.save)

    async def add_save_method(
        self, save_method: Callable[[], Coroutine[Any, Any, None]]
    ):
        """
        添加父配置项的保存方法

        Parameters
        ----------
        save_method: Callable[[], Coroutine[Any, Any, None]]
            保存方法, 必须是一个协程函数, 无参数, 无返回值
        """

        if save_method != self.save and save_method not in self._save_methods:
            self._save_methods.append(save_method)

        for sub_config in self.data.values():
            await sub_config.add_save_method(save_method)

    async def _run_save_methods(self):
        """执行去重后的保存方法列表。"""
        if not self._save_methods:
            return
        unique_save_methods: list[Callable[[], Coroutine[Any, Any, None]]] = []
        for save_method in self._save_methods:
            if save_method not in unique_save_methods:
                unique_save_methods.append(save_method)
        await asyncio.gather(*(save_method() for save_method in unique_save_methods))

    async def _commit_changes(self):
        """统一变更提交：本地保存一次 + 广播保存回调一次。"""
        if self.file:
            await self.save()
        await self._run_save_methods()

    async def load(self, data: dict) -> bool:
        """
        从字典加载配置数据

        这个方法会遍历字典中的配置项, 并将其设置到对应的 ConfigBase 实例中。
        如果字典中包含 "instances" 键, 则会加载子配置项, 这些子配置项应该是 ConfigBase 子类的实例。
        如果字典中没有 "instances" 键, 则清空当前配置项。

        Parameters
        ----------
        data: dict
            配置数据字典

        Returns
        -------
        bool
            是否因数据规范化/纠错而产生了写入（dirty）
        """

        source_data = deepcopy(data) if isinstance(data, dict) else {}

        self.order = []
        self.data = {}

        if not source_data.get("instances"):
            # 修复边界情况：当旧数据存在但新数据为空时，仍需标记 dirty 以触发保存写回
            is_dirty = bool(source_data)
            if is_dirty:
                await self._commit_changes()
            return is_dirty

        for instance in source_data["instances"]:
            if not isinstance(instance, dict) or not source_data.get(
                instance.get("uid")
            ):
                continue

            type_name = instance.get("type")

            if type_name in self.sub_config_type:
                self.order.append(uuid.UUID(instance["uid"]))
                self.data[self.order[-1]] = self.sub_config_type[type_name]()
                await self.data[self.order[-1]].load(source_data[instance["uid"]])

                # 重建出来的子配置要挂上父级保存回调（#174），否则复制脚本、任务
                # 收尾整表写回之后，对这些子配置的修改只改内存、不落盘。放在子配置
                # load 之后：它自己的纠错保存不该触发父级半途落盘。
                for save_method in self._save_methods:
                    await self.data[self.order[-1]].add_save_method(save_method)
                if self.file:
                    await self.data[self.order[-1]].add_save_method(self.save)

        normalized_data = await self.toDict(if_decrypt=False)
        is_dirty = normalized_data != source_data

        if is_dirty:
            await self._commit_changes()

        return is_dirty

    async def toDict(
        self, if_decrypt: bool = True, regenerate_uuids: bool = False
    ) -> dict[str, list | dict]:
        """
        将配置项转换为字典

        Arguments
        ----------
        if_decrypt: bool
            是否解密数据, 默认为 True
        regenerate_uuids: bool
            是否重新生成 UUID, 默认为 False

        Returns
        -------
        Dict[str, Union[list, dict]]
            配置项数据字典
        """

        uuid_book: dict[uuid.UUID, uuid.UUID] = {
            _: uuid.uuid4() if regenerate_uuids else _ for _ in self.order
        }

        data: dict[str, list | dict] = {
            "instances": [
                {"uid": str(uuid_book[_]), "type": type(self.data[_]).__name__}
                for _ in self.order
            ]
        }
        for uid, config in self.items():
            data[str(uuid_book[uid])] = await config.toDict(
                if_decrypt, regenerate_uuids
            )

        return data

    async def save(self):
        """保存配置"""

        if not self.file:
            raise ValueError("文件路径未设置, 请先调用 `connect` 方法连接配置文件")

        # 序列化与落盘整体串行, 保证连续两次保存的落盘顺序与调用顺序一致
        async with self._save_lock:
            data = await self.toDict(if_decrypt=False)
            await asyncio.to_thread(write_file, self.file, data)

    def keys(self):
        """返回配置项的所有唯一标识符"""

        return iter(self.order)

    def values(self):
        """返回配置项的所有实例"""

        if not self.data:
            return iter(())

        return (self.data[_] for _ in self.order)

    def items(self):
        """返回配置项的所有唯一标识符和实例的元组"""

        return zip(self.keys(), self.values())
