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
    # 静态客户端只使用宿主公开的配置基类，运行时再加入已启用的插件类型。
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
