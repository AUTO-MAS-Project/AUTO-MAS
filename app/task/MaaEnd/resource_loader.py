#   AUTO-MAS: A Multi-Script, Multi-Config Management and Automation Software
#   Copyright © 2025-2026 AUTO-MAS Team

#   This file is part of AUTO-MAS.

#   AUTO-MAS is free software: you can redistribute it and/or modify
#   it under the terms of the GNU Affero General Public License as
#   published by the Free Software Foundation, either version 3 of
#   the License, or (at your option) any later version.

#   AUTO-MAS is distributed in the hope that it will be useful,
#   but WITHOUT ANY WARRANTY; without even the implied warranty of
#   MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
#   GNU Affero General Public License for more details.

#   You should have received a copy of the GNU Affero General Public License
#   along with AUTO-MAS. If not, see <https://www.gnu.org/licenses/>.


import hashlib
import json
import re
from copy import deepcopy
from pathlib import Path
from threading import RLock
from typing import Any

import json5

from app.utils import MAAEND_INVENTORY_TARGET_DEFAULTS, get_logger
from app.utils import io as _utils_io

logger = get_logger("MaaEnd 资源加载器")

SUPPORTED_CONTROLLER_PROTOCOLS = frozenset({"Adb", "Win32"})
LEGACY_CONTROLLER_PROTOCOLS = {"ADB": "Adb", "Win32-Front": "Win32"}

AUTO_ESSENCE_WEAPONS_PREFIX = "AutoEssenceWeapons"


def _normalize_language(language: str) -> str:
    return (
        "zh_cn" if language.lower() == "system" else language.lower().replace("-", "_")
    )


class MaaEndResourceLoader:
    """按 MaaEnd 根目录缓存解析后的动态资源。"""

    _disk_cache_version = 6
    _loader_cache: dict[Path, "MaaEndResourceLoader"] = {}
    _cache_lock = RLock()

    def __init__(
        self,
        root_path: Path,
        file_cache: dict[Path, tuple[tuple, Any]] | None = None,
    ):
        self.root_path = root_path.resolve()
        self._file_cache = dict(file_cache or {})
        self._cache_dirty = False
        self._interface: dict[str, Any] = {}
        self._locales: dict[str, dict[str, str]] = {}
        self._tasks: list[dict[str, Any]] = []
        self._pretasks: list[dict[str, Any]] = []
        self._task_options: dict[str, dict[str, Any]] = {}
        self._options: dict[str, Any] = {}
        self._tasks_loaded = False
        self._load_all_resources()
        self._resource_signature = self._current_signature()

    @classmethod
    def get_cached(
        cls,
        root_path: Path,
        force_reload: bool = False,
    ) -> "MaaEndResourceLoader":
        """校验资源指纹，并读取磁盘缓存或重新解析资源。"""

        root_path = root_path.resolve()
        with cls._cache_lock:
            cached = cls._loader_cache.get(root_path)
            if cached is not None and not force_reload:
                if cached._current_signature() == cached._resource_signature:
                    return cached

                logger.info(f"MaaEnd 源文件资源缓存已失效，重新解析：{root_path}")
                try:
                    loader = cls(root_path, file_cache=cached._file_cache)
                except Exception as error:
                    raise ValueError(f"MaaEnd 文件不完整: {error}") from error
                cls._loader_cache[root_path] = loader
                loader._save_disk_cache()
                return loader

            if force_reload:
                cls._loader_cache.pop(root_path, None)

            if not force_reload:
                loader = cls._load_from_disk_cache(root_path)
                if loader is not None:
                    cls._loader_cache[root_path] = loader
                    return loader

            try:
                loader = cls(root_path)
            except Exception as error:
                raise ValueError(f"MaaEnd 文件不完整: {error}") from error
            cls._loader_cache[root_path] = loader
            loader._save_disk_cache()
            return loader

    @classmethod
    def get_loaded(cls, root_path: Path) -> "MaaEndResourceLoader":
        """读取并校验已经载入进程内存的资源。"""

        return cls.get_cached(root_path)

    @classmethod
    def _disk_cache_path(cls, root_path: Path) -> Path:
        cache_key = hashlib.sha256(
            str(root_path).casefold().encode("utf-8")
        ).hexdigest()
        return Path.cwd() / "data/cache/maaend_resource_loader" / f"{cache_key}.json"

    @staticmethod
    def _file_signature(path: Path) -> tuple:
        try:
            stat = path.stat()
        except OSError:
            return ("missing", str(path), 0, 0)
        return ("file", str(path), stat.st_mtime_ns, stat.st_size)

    @classmethod
    def _load_from_disk_cache(
        cls,
        root_path: Path,
    ) -> "MaaEndResourceLoader | None":
        cache_path = cls._disk_cache_path(root_path)
        if not cache_path.is_file():
            return None

        try:
            payload = json.loads(cache_path.read_text(encoding="utf-8"))
            if (
                not isinstance(payload, dict)
                or payload.get("version") != cls._disk_cache_version
            ):
                return None

            file_cache: dict[Path, tuple[tuple, Any]] = {}
            for raw_path, entry in payload["files"].items():
                signature = tuple(entry["signature"])
                path = Path(raw_path)
                if cls._file_signature(path) == signature:
                    file_cache[path] = (signature, entry["data"])

            loader = cls(root_path, file_cache=file_cache)
            loader._save_disk_cache()
            logger.info(f"读取 MaaEnd 源文件资源缓存：{root_path}")
            return loader
        except Exception as error:
            logger.warning(f"读取 MaaEnd 源文件资源缓存失败，重新解析资源：{error}")
            return None

    def _save_disk_cache(self) -> None:
        if not self._cache_dirty:
            return

        cache_path = self._disk_cache_path(self.root_path)
        try:
            payload = {
                "version": self._disk_cache_version,
                "files": {
                    str(path): {
                        "signature": list(signature),
                        "data": data,
                    }
                    for path, (signature, data) in self._file_cache.items()
                },
            }
            _utils_io.atomic_write(
                cache_path,
                json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            )
            self._cache_dirty = False
            logger.debug(f"已更新 MaaEnd 源文件资源缓存：{cache_path}")
        except Exception as error:
            logger.warning(f"写入 MaaEnd 源文件资源缓存失败：{error}")

    def _read_json5(self, path: Path) -> Any:
        # 解析结果只读（对外 get_* 才做 deepcopy），缓存与调用方共用同一份对象
        path = path.resolve()
        signature = self._file_signature(path)

        cached = self._file_cache.get(path)
        if cached is not None and cached[0] == signature:
            return cached[1]

        text = path.read_text(encoding="utf-8")
        # 大部分上游资源是标准 JSON，优先走 C 解析器；注释、尾逗号仍由 JSON5 处理。
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            data = json5.loads(text)
        self._file_cache[path] = (signature, data)
        self._cache_dirty = True
        return data

    def _load_all_resources(self) -> None:
        interface_path = self.root_path / "interface.json"
        interface = self._read_json5(interface_path)
        if not isinstance(interface, dict):
            raise ValueError("MaaEnd interface 不是 JSON 对象")

        self._interface = interface
        active_paths = {interface_path.resolve()}
        for language, relative_path in interface["languages"].items():
            locale_path = (interface_path.parent / relative_path).resolve()
            active_paths.add(locale_path)
            locale = self._read_json5(locale_path)
            if not isinstance(locale, dict):
                raise ValueError(f"MaaEnd 本地化资源不是 JSON 对象: {relative_path}")
            self._locales[_normalize_language(str(language))] = locale

        imports = interface.get("import", [])
        if not isinstance(imports, list):
            raise ValueError("MaaEnd interface.import 不是列表")

        active_paths.update(
            (interface_path.parent / relative_path).resolve()
            for relative_path in imports
            if isinstance(relative_path, str)
        )

        # MaaEnd 2.28 将 AutoEssence 拆为多个 option-only 文件。按 tasks 下的
        # 第一级目录合并，而不是只读取文件名恰好为 AutoEssence 的那一份。
        self._task_options.clear()
        for relative_path in imports:
            if not isinstance(relative_path, str):
                continue
            try:
                task_data = self._read_json5(interface_path.parent / relative_path)
            except (OSError, ValueError) as error:
                logger.warning(
                    f"MaaEnd 任务选项资源读取失败，已跳过 {relative_path}: {error}"
                )
                continue
            if not isinstance(task_data, dict):
                logger.warning(
                    f"MaaEnd 任务资源不是 JSON 对象，已跳过: {relative_path}"
                )
                continue
            options = task_data.get("option")
            if options is None:
                continue
            if not isinstance(options, dict):
                logger.warning(f"MaaEnd 任务选项格式错误，已跳过: {relative_path}")
                continue
            parts = Path(relative_path).parts
            task_key = (
                Path(parts[1]).stem
                if len(parts) > 1 and parts[0] == "tasks"
                else Path(relative_path).stem
            )
            self._task_options.setdefault(task_key, {}).update(options)

        self._options = self._build_options("zh_cn")
        stale_paths = set(self._file_cache) - active_paths
        for path in stale_paths:
            self._file_cache.pop(path, None)
        self._cache_dirty = self._cache_dirty or bool(stale_paths)

    def _load_task_resources(self) -> None:
        with self._cache_lock:
            if self._tasks_loaded:
                return

            interface_path = self.root_path / "interface.json"
            for relative_path in self._interface["import"]:
                try:
                    task_data = self._read_json5(interface_path.parent / relative_path)
                except (OSError, ValueError) as error:
                    logger.warning(
                        f"MaaEnd 任务资源读取失败，已跳过 {relative_path}: {error}"
                    )
                    continue
                if not isinstance(task_data, dict):
                    logger.warning(f"MaaEnd 任务资源格式错误，已跳过: {relative_path}")
                    continue
                tasks = task_data.get("task", [])
                if not isinstance(tasks, list):
                    logger.warning(f"MaaEnd 任务列表格式错误，已跳过: {relative_path}")
                    continue
                self._tasks.extend(task for task in tasks if isinstance(task, dict))

                raw_pretasks = task_data.get("pretask")
                pretasks = (
                    raw_pretasks
                    if isinstance(raw_pretasks, list)
                    else [raw_pretasks]
                    if isinstance(raw_pretasks, dict)
                    else []
                )
                self._pretasks.extend(
                    pretask for pretask in pretasks if isinstance(pretask, dict)
                )

            self._tasks_loaded = True
            self._resource_signature = self._current_signature()
            self._save_disk_cache()

    def _current_signature(self) -> tuple:
        interface_path = (self.root_path / "interface.json").resolve()
        paths = set(self._file_cache)
        paths.add(interface_path)
        paths.update(
            (interface_path.parent / relative_path).resolve()
            for relative_path in self._interface["languages"].values()
        )
        paths.update(
            (interface_path.parent / relative_path).resolve()
            for relative_path in self._interface["import"]
        )
        return tuple(
            self._file_signature(path)
            for path in sorted(paths, key=lambda item: str(item))
        )

    def _get_locale(self, language: str) -> dict[str, str]:
        language = _normalize_language(language)
        try:
            return self._locales[language]
        except KeyError as error:
            raise ValueError(
                f"MaaEnd 不支持语言 {language}: {self.root_path / 'interface.json'}"
            ) from error

    @staticmethod
    def _localize_options(
        cases: list[dict[str, Any]],
        locale: dict[str, str],
    ) -> list[dict[str, str]]:
        result = []
        for case in cases:
            label = case.get("label")
            if isinstance(label, str) and label.startswith("$"):
                try:
                    label = locale[label[1:]]
                except KeyError as error:
                    raise ValueError(
                        f"MaaEnd 选项缺少本地化文本: {case['name']}"
                    ) from error
            result.append({"label": label or case["name"], "value": case["name"]})
        return result

    def _auto_collect_groups(self, locale: dict[str, str]) -> list[dict[str, Any]]:
        """按上游地区分组透传旧版路线或新版采集物品选项。

        2.36 测试版将 RareRoutes/CommonRoutes 改为 RareItems/CommonItems，
        选项值也由路线编号改为物品 ID，不在两者之间推断对应关系。
        """
        options = self._task_options.get("AutoCollect", {})
        groups = []
        for name, option in options.items():
            if not name.startswith("AutoCollect") or option.get("type") != "checkbox":
                continue
            if name == "AutoCollectRoutes":
                config_key = "AutoCollectRoutes"
                region = ""
            elif name.endswith(("RareRoutes", "RareItems")):
                config_key = "AutoCollectRoutes"
                suffix = "RareItems" if name.endswith("RareItems") else "RareRoutes"
                region = name.removesuffix(suffix)
            elif name.endswith(("CommonRoutes", "CommonItems")):
                config_key = "AutoCollectCommonRoutes"
                suffix = (
                    "CommonItems" if name.endswith("CommonItems") else "CommonRoutes"
                )
                region = name.removesuffix(suffix)
                if region == "AutoCollect":
                    region = ""
            else:
                continue
            cases = option.get("cases", [])
            region_option = options.get(region, {})
            if region and not (
                region_option.get("type") == "switch"
                and any(
                    name in case.get("option", [])
                    for case in region_option.get("cases", [])
                )
            ):
                raise ValueError(f"MaaEnd 采集地区声明不匹配: {name}")
            groups.append(
                {
                    "value": name,
                    "label": self._localize_options([dict(option, name=name)], locale)[
                        0
                    ]["label"],
                    "region": region,
                    "regionLabel": self._localize_options(
                        [dict(region_option, name=region)], locale
                    )[0]["label"]
                    if region
                    else "",
                    "configKey": config_key,
                    "options": self._localize_options(cases, locale),
                    "defaultCases": option.get(
                        "default_case", [case["name"] for case in cases]
                    ),
                }
            )
        return groups

    def write_auto_collect_options(
        self, task: dict[str, Any], routes: dict[str, list[str]]
    ) -> None:
        """将排程后的路线写入当前安装版本声明的选项。"""
        groups = self._options["autoCollectGroups"]
        if not groups:
            raise ValueError("MaaEnd 自动采集路线读取失败，请检查安装资源")
        values = task.setdefault("optionValues", {})
        # 移除被新版替代的旧字段；真实字段与地区开关均来自同一份资源。
        names = {group["value"] for group in groups}
        for name in list(values):
            if (
                name.startswith("AutoCollect")
                and name.endswith(("Routes", "RareItems", "CommonItems"))
                and name not in names
            ):
                values.pop(name, None)
        for group in groups:
            values[group["value"]] = {
                "type": "checkbox",
                "caseNames": routes.get(group["value"], []),
            }
        for region in {group["region"] for group in groups if group["region"]}:
            values[region] = {
                "type": "switch",
                "value": any(
                    routes.get(group["value"])
                    for group in groups
                    if group["region"] == region
                ),
            }
        options = self._task_options["AutoCollect"]
        if "AutoCollectSchedule" in options:
            values["AutoCollectSchedule"] = {
                "type": "checkbox",
                "caseNames": [
                    case["name"] for case in options["AutoCollectSchedule"]["cases"]
                ],
            }

    def _build_options(self, language: str) -> dict[str, Any]:
        locale = self._get_locale(language)
        controller_cases = [
            controller
            for controller in self._interface["controller"]
            if controller["type"] in SUPPORTED_CONTROLLER_PROTOCOLS
        ]
        essence_options = self._task_options.get("AutoEssence", {})
        essence_location_cases: list[dict[str, Any]] = []
        # Location 模式使用拆分后的 SelectLocation；旧版仍只有 ChooseLocation。
        for option_name in ("AutoEssenceSelectLocation", "AutoEssenceChooseLocation"):
            option = essence_options.get(option_name)
            cases = option.get("cases") if isinstance(option, dict) else None
            if isinstance(cases, list):
                essence_location_cases = cases
                break

        menu_option = essence_options.get("AutoEssenceMenu")
        menu_cases = (
            menu_option.get("cases", []) if isinstance(menu_option, dict) else []
        )
        essence_menus = (
            self._localize_options(menu_cases, locale)
            if isinstance(menu_cases, list)
            else []
        )

        # 分组完整来自资源声明：上游增删武器类型时这里无需改动。
        target_groups: list[dict[str, Any]] = []
        for option_name, option in essence_options.items():
            if not option_name.startswith(AUTO_ESSENCE_WEAPONS_PREFIX):
                continue
            group_value = option_name[len(AUTO_ESSENCE_WEAPONS_PREFIX) :]
            cases = option.get("cases") if isinstance(option, dict) else None
            if not group_value or not isinstance(cases, list):
                continue
            switch = essence_options.get(f"AutoEssenceWeaponType{group_value}")
            switch_label = switch.get("label") if isinstance(switch, dict) else None
            if isinstance(switch_label, str) and switch_label.startswith("$"):
                switch_label = locale.get(switch_label[1:], group_value)
            target_groups.append(
                {
                    "value": group_value,
                    "label": switch_label or group_value,
                    "options": self._localize_options(cases, locale),
                }
            )

        return {
            "crisisDrills": self._localize_options(
                self._task_options.get("ProtocolSpace", {})
                .get("CrisisDrills", {})
                .get("cases", []),
                locale,
            ),
            "inventory": self._inventory_options(locale),
            "autoCollectGroups": self._auto_collect_groups(locale),
            "servers": self._localize_options(
                self._task_options.get("pretasks", {})
                .get("LaunchGamePCRegion", {})
                .get("cases", []),
                locale,
            ),
            "controllers": self._localize_options(controller_cases, locale),
            "controllerTypes": {
                controller["name"]: controller["type"]
                for controller in controller_cases
            },
            "essenceLocations": self._localize_options(essence_location_cases, locale),
            "essenceMenus": essence_menus,
            "essenceTargetWeaponGroups": target_groups,
        }

    def validate_crisis_drills(self, value: str) -> None:
        """按当前安装版本校验危境预演任务，不维护高阶培养清单。"""
        if value not in {item["value"] for item in self._options["crisisDrills"]}:
            raise ValueError(
                "当前 MaaEnd 不支持所选高阶培养任务，请更新 MaaEnd 或重新选择"
            )

    def _inventory_options(self, locale: dict[str, str]) -> dict[str, Any] | None:
        """枚举上游库存输入声明，不维护材料与关卡的映射。"""

        options = self._task_options.get("ProtocolSpace", {})
        mode = options.get("ProtocolSpaceMode", {})
        if not any(
            case.get("name") == "TargetInventory" for case in mode.get("cases", [])
        ):
            return None
        limits = options.get("SupplyPlanLimits", {})
        inputs = limits.get("inputs", [])
        claim = options.get("ProtocolSpaceObtainModeClaim", {})
        if limits.get("type") != "input" or not inputs or not claim.get("cases"):
            raise ValueError("MaaEnd 库存目标声明不完整，请更新或重新安装 MaaEnd")
        description = limits.get("description", "")
        if description.startswith("$"):
            description = locale[description[1:]]
        localized = self._localize_options(inputs, locale)
        for item in localized:
            # 上游标签含 Markdown 图标，库存表格保留原生材料名称。
            item["label"] = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", item["label"]).strip()
        return {
            "description": description,
            "inputs": localized,
            "claimModes": self._localize_options(claim["cases"], locale),
        }

    def write_inventory_options(
        self,
        task: dict[str, Any],
        limits: str,
        claim_mode: str,
        *,
        use_medication: bool,
    ) -> None:
        """校验并透传库存覆写值；未指定的输入使用 MAS 固定默认值。"""

        inventory = self._options["inventory"]
        if inventory is None:
            raise ValueError("当前 MaaEnd 不支持 IMS 库存计划，请更新 MaaEnd")
        supplied = json.loads(limits)
        inputs = self._task_options["ProtocolSpace"]["SupplyPlanLimits"]["inputs"]
        names = {item["name"] for item in inputs}
        if not isinstance(supplied, dict) or set(supplied) - names:
            raise ValueError("IMS 库存目标包含当前 MaaEnd 不支持的材料，请重新配置")
        values = {}
        for item in inputs:
            value = supplied.get(
                item["name"], MAAEND_INVENTORY_TARGET_DEFAULTS.get(item["name"], "0")
            )
            if not isinstance(value, str) or not re.fullmatch(item["verify"], value):
                raise ValueError(
                    "IMS 库存目标的格式或范围不符合当前 MaaEnd 的要求，请重新配置"
                )
            values[item["name"]] = value
        if not any(int(value) > 0 for value in values.values()):
            raise ValueError("IMS 库存计划尚未设置目标，请至少填写一项大于 0 的目标")
        if claim_mode not in {item["value"] for item in inventory["claimModes"]}:
            raise ValueError("IMS 领取方式已不受当前 MaaEnd 支持，请重新选择")
        medication = "UseMedication" if use_medication else "EndTask"
        medication_option = self._task_options["ProtocolSpace"].get(
            "ProtocolSpaceUseSpMedication", {}
        )
        if medication not in {
            case["name"] for case in medication_option.get("cases", [])
        }:
            raise ValueError("MaaEnd 库存任务理智药选项不完整，请更新 MaaEnd")
        task.setdefault("optionValues", {}).update(
            {
                "ProtocolSpaceMode": {"type": "select", "caseName": "TargetInventory"},
                "SupplyPlanLimits": {"type": "input", "values": values},
                "ProtocolSpaceObtainModeClaim": {
                    "type": "select",
                    "caseName": claim_mode,
                },
                "ProtocolSpaceUseSpMedication": {
                    "type": "select",
                    "caseName": medication,
                },
            }
        )

    def get_options(self) -> dict[str, Any]:
        self._load_task_resources()
        return {
            **deepcopy(self._options),
            "projectName": self._interface.get("name", "mxu"),
            "projectVersion": self._interface.get("version", ""),
            "launchGameControllers": self.pretask_controllers("LaunchGamePC"),
            "gameSettingControllers": self.pretask_controllers("GameSetting"),
        }

    def pretask_controllers(self, pretask_name: str) -> list[str]:
        """读取公开预任务声明支持的控制器，未限制时使用全部控制器。"""

        self._load_task_resources()
        for pretask in self._pretasks:
            if pretask.get("name") == pretask_name:
                return list(
                    pretask.get("controller")
                    or [item["name"] for item in self._interface["controller"]]
                )
        return []

    def resolve_launch_mode(self, launch_mode: str, controller_name: str) -> str:
        """按公开启动能力解析旧 Client 配置，显式选择保持不变。"""

        if launch_mode != "Client":
            return launch_mode
        return (
            "MaaEnd"
            if controller_name in self.pretask_controllers("LaunchGamePC")
            else "MAS"
        )

    def has_task_option(self, task_name: str, option_name: str) -> bool:
        """判断当前 MaaEnd 资源是否声明了某个任务选项。"""

        return option_name in self._task_options.get(task_name, {})

    def default_essence_location(self) -> str | None:
        """只接受当前版本明确声明的默认地点，不推测未声明的值。"""
        option = self._task_options.get("AutoEssence", {}).get(
            "AutoEssenceSelectLocation"
        )
        if not isinstance(option, dict) or option.get("type") != "select":
            return None
        default = option.get("default_case")
        cases = option.get("cases")
        if isinstance(default, str) and default and isinstance(cases, list):
            if any(
                isinstance(case, dict) and case.get("name") == default for case in cases
            ):
                return default
        return None

    def has_task(self, task_name: str) -> bool:
        """判断当前 MaaEnd 资源是否声明了某个任务。"""

        self._load_task_resources()
        return any(
            isinstance(task, dict) and task.get("name") == task_name
            for task in self._tasks
        )

    def has_pretask(self, pretask_name: str) -> bool:
        """判断当前 MaaEnd 资源是否声明了指定 PI V2 预任务。"""

        self._load_task_resources()
        return any(pretask.get("name") == pretask_name for pretask in self._pretasks)

    def get_interface_i18n(self, language: str) -> dict[str, str]:
        return deepcopy(self._get_locale(language))

    def get_controller_protocol(self, controller_name: str) -> str:
        for controller in self._interface["controller"]:
            if controller["name"] == controller_name:
                protocol = controller["type"]
                if protocol not in SUPPORTED_CONTROLLER_PROTOCOLS:
                    raise ValueError(f"MaaEnd 控制器协议不受支持: {protocol}")
                return protocol
        if controller_name in LEGACY_CONTROLLER_PROTOCOLS:
            return LEGACY_CONTROLLER_PROTOCOLS[controller_name]
        raise ValueError(
            f"MaaEnd 控制器不存在: {controller_name} ({self.root_path / 'interface.json'})"
        )

    def get_task_i18n(self, language: str) -> dict[str, str]:
        self._load_task_resources()
        locale = self._get_locale(language)
        result = {}
        for task in self._tasks:
            label = task["label"]
            if isinstance(label, str) and label.startswith("$"):
                try:
                    label = locale[label[1:]]
                except KeyError as error:
                    raise ValueError(
                        f"MaaEnd 任务缺少本地化文本: {task['name']}"
                    ) from error
            result[task["name"]] = label
        return result


def load_maaend_interface_i18n(root_path: Path, language: str) -> dict[str, str]:
    """从内存资源加载 MaaEnd Interface 本地化文本。"""

    return MaaEndResourceLoader.get_loaded(root_path).get_interface_i18n(language)


def load_maaend_controller_protocol(root_path: Path, controller_name: str) -> str:
    """从内存资源读取 MaaEnd 控制器协议。"""

    return MaaEndResourceLoader.get_loaded(root_path).get_controller_protocol(
        controller_name
    )


def load_maaend_options(root_path: Path, force_reload: bool = False) -> dict[str, Any]:
    """校验缓存并加载 MaaEnd 控制器与基质刷取选项。"""

    return MaaEndResourceLoader.get_cached(
        root_path,
        force_reload=force_reload,
    ).get_options()


def try_load_maaend_options(root_path: Path) -> dict[str, Any] | None:
    """尝试预加载 MaaEnd 动态选项，失败时记录原因并跳过。"""

    try:
        return load_maaend_options(root_path)
    except Exception as error:
        logger.warning(f"MaaEnd 动态资源加载失败: {error}")
        return None


def get_loaded_maaend_options(root_path: Path) -> dict[str, Any]:
    """直接读取进程内存中的 MaaEnd 动态选项。"""

    return MaaEndResourceLoader.get_loaded(root_path).get_options()


def maaend_task_option_supported(
    root_path: Path, task_name: str, option_name: str
) -> bool:
    """从已载入资源判断任务是否声明了指定选项。"""

    return MaaEndResourceLoader.get_loaded(root_path).has_task_option(
        task_name, option_name
    )


def maaend_task_supported(root_path: Path, task_name: str) -> bool:
    """从已载入资源判断 MaaEnd 是否声明了指定任务。"""

    return MaaEndResourceLoader.get_loaded(root_path).has_task(task_name)


def load_maaend_task_i18n(root_path: Path, language: str) -> dict[str, str]:
    """从内存资源加载 MaaEnd 任务名称映射。"""

    return MaaEndResourceLoader.get_loaded(root_path).get_task_i18n(language)
