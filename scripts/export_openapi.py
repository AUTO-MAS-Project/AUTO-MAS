"""为 yarn openapi 导出宿主路由和配置基类，不启动应用或加载插件。"""

import json
import sys
from contextlib import redirect_stdout
from pathlib import Path

from fastapi import FastAPI


def host_openapi() -> dict:
    import app.api as api
    from app.config.wire import config_contract
    from app.models.config.game import GameEntry
    from app.models.config.plan import PlanEntry
    from app.models.config.plugin_script import ScriptEntry, UserEntry
    from app.plugin.openapi import add_script_contract, base_openapi, contract_ref

    host = FastAPI(title="AUTO-MAS", version="1.0.0")
    for name in api.__all__:
        host.include_router(getattr(api, name))

    document = base_openapi(host)
    schemas = document["components"]["schemas"]
    # 类型键由运行时登记，内置选项不能作为静态客户端的完整枚举。
    for name in (
        "ScriptCreateIn",
        "ScriptIndexItem",
        "UserIndexItem",
        "PlanCreateIn",
        "PlanIndexItem",
    ):
        schemas[name]["properties"]["type"].pop("enum", None)
    add_script_contract(schemas, ScriptEntry, "script")
    add_script_contract(schemas, UserEntry, "user")
    add_script_contract(schemas, PlanEntry, "plan")
    schemas["GameGetOut"]["properties"]["data"]["additionalProperties"] = contract_ref(
        schemas, config_contract(GameEntry, include_collections=True)
    )
    return document


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    with redirect_stdout(sys.stderr):
        document = host_openapi()
    json.dump(document, sys.stdout)
