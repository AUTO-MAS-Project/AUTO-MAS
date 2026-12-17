"""将当前插件声明的配置契约合入宿主 OpenAPI，类型来自实际配置模型。"""

from collections.abc import Iterable
from typing import Literal

from fastapi import FastAPI
from fastapi.openapi.utils import get_openapi
from pydantic import BaseModel

from app.config import ConfigEntry
from app.config.wire import config_contract
from app.plugin.base.game import GameAdapterPlugin, GameTypeDecl
from app.plugin.base.script import ScriptAdapterPlugin, ScriptTypeDecl


def contract_ref(schemas: dict, contract: type[BaseModel]) -> dict[str, str]:
    """将配置模型连同嵌套定义加入文档，返回其引用。"""
    schema = contract.model_json_schema(ref_template="#/components/schemas/{model}")
    schemas.update(schema.pop("$defs", {}))
    schemas[contract.__name__] = schema
    return {"$ref": f"#/components/schemas/{contract.__name__}"}


def extend_game_contracts(
    document: dict, declarations: Iterable[tuple[str, GameTypeDecl]]
) -> dict:
    """游戏及嵌套设备从已启用插件的真实配置生成契约。"""
    schemas = document["components"]["schemas"]
    if "GameGetOut" not in schemas:
        return document
    choices = []
    inputs = []
    device_inputs = []
    keys = []
    for key, declaration in declarations:
        keys.append(key)
        projections: tuple[
            tuple[type[ConfigEntry], Literal["input", "output"], list[dict[str, str]]],
            ...,
        ] = (
            (declaration.game_class, "output", choices),
            (declaration.game_class, "input", inputs),
            (declaration.device_class, "input", device_inputs),
        )
        for entry_type, mode, destination in projections:
            contract = config_contract(
                entry_type,
                mode=mode,
                include_collections=mode == "output",
                extra="forbid" if mode == "input" else "ignore",
            )
            destination.append(contract_ref(schemas, contract))
    if choices:
        schemas["GameGetOut"]["properties"]["data"]["additionalProperties"] = {
            "anyOf": choices
        }
        schemas["GameCreateIn"]["properties"]["type"]["enum"] = keys
        schemas["GameCreateIn"]["properties"]["data"] = {"anyOf": inputs}
        schemas["GameUpdateIn"]["properties"]["data"] = {"anyOf": inputs}
        schemas["GameDeviceUpdateIn"]["properties"]["data"] = {"anyOf": device_inputs}
    return document


def add_script_contract(
    schemas: dict,
    entry_type: type[ConfigEntry],
    kind: Literal["script", "user", "plan"],
) -> None:
    """将配置类的读写契约加入对应的公共接口联合。"""
    bindings = {
        "script": [
            ("ScriptCreateOut", "data"),
            ("ScriptGetOut", "data", "additionalProperties"),
        ],
        "user": [
            ("UserCreateOut", "data"),
            ("UserGetOut", "data", "additionalProperties"),
        ],
        "plan": [("PlanConfigData",)],
    }

    for mode in ("output", "input"):
        contract = config_contract(
            entry_type,
            mode=mode,
            extra="forbid" if kind == "plan" and mode == "input" else "ignore",
        )
        ref = contract_ref(schemas, contract)
        targets = (
            bindings[kind]
            if mode == "output"
            else [("PlanConfigDataInput",)]
            if kind == "plan"
            else [("ScriptUpdateIn" if kind == "script" else "UserUpdateIn", "data")]
        )
        for target in targets:
            slot = schemas[target[0]]
            if len(target) > 1:
                slot = slot["properties"][target[1]]
            if len(target) > 2:
                slot = slot[target[2]]
            choices = slot["anyOf"]
            choices[:] = [
                item
                for item in choices
                if item != {"$ref": "#/components/schemas/BaseModel"}
            ]
            if ref not in choices:
                choices.append(ref)


def extend_script_contracts(
    document: dict, declarations: Iterable[tuple[str, ScriptTypeDecl]]
) -> dict:
    """补入已启用插件的配置及公共 CRUD 类型选项。"""
    schemas = document["components"]["schemas"]

    def add_option(model, field, value):
        """向公开标识字段补入当前插件声明的取值，保留原有内置枚举顺序。"""
        values = schemas[model]["properties"][field].setdefault("enum", [])
        if value not in values:
            values.append(value)

    for key, decl in declarations:
        add_option("ScriptCreateIn", "type", key)
        add_option("ScriptIndexItem", "type", decl.script_type.__name__)
        add_option("UserIndexItem", "type", decl.user_type.__name__)
        add_script_contract(schemas, decl.script_type, "script")
        add_script_contract(schemas, decl.user_type, "user")
        if decl.plan_type is not None:
            add_script_contract(schemas, decl.plan_type, "plan")
            add_option("PlanIndexItem", "type", decl.plan_type.__name__)
            add_option("PlanCreateIn", "type", decl.plan_type.__name__)
    return document


def base_openapi(app: FastAPI) -> dict:
    """从给定路由生成基础文档，统一处理动态编辑器的判别联合。"""
    document = get_openapi(
        title=app.title,
        version=app.version,
        description=app.description,
        routes=app.routes,
    )
    schemas = document.get("components", {}).get("schemas", {})
    if "ConfigEditorContext" in schemas:
        variants = schemas["ConfigEditorContext"]["properties"]["blocks"]["anyOf"]
        blocks = next(variant for variant in variants if variant["type"] == "array")
        # TypeScript 生成器只识别数组项的引用和枚举，不解析内联 oneOf 与 const。
        union = blocks["items"]
        schemas["ConfigBlockOut"] = union
        blocks["items"] = {"$ref": "#/components/schemas/ConfigBlockOut"}
        for ref in union["discriminator"]["mapping"].values():
            kind = schemas[ref.rsplit("/", 1)[-1]]["properties"]["kind"]
            kind["enum"] = [kind.pop("const")]
    return document


def bind_openapi(app: FastAPI) -> None:
    """为宿主安装按当前启用声明生成的 OpenAPI，插件装卸会清除原有缓存。"""

    def openapi():
        """生成宿主端点与已启用插件的同源契约，缓存到下次插件装卸为止。"""
        from app.core.plugin import Plugin

        if app.openapi_schema is None:
            document = base_openapi(app)
            declarations = [
                (record._plugin_cls.script_type_key, Plugin.script_types[record.uid])
                for record in Plugin.list_plugins()
                if record.uid in Plugin.script_types
                and record._plugin_cls is not None
                and issubclass(record._plugin_cls, ScriptAdapterPlugin)
            ]
            document = extend_script_contracts(document, declarations)
            game_declarations = [
                (record._plugin_cls.game_type_key, Plugin.game_types[record.uid])
                for record in Plugin.list_plugins()
                if record.uid in Plugin.game_types
                and record._plugin_cls is not None
                and issubclass(record._plugin_cls, GameAdapterPlugin)
            ]
            app.openapi_schema = extend_game_contracts(document, game_declarations)
        return app.openapi_schema

    app.openapi = openapi
