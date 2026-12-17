"""MCP 工具保留共享计划模型和递归任务树的校验契约。"""

import asyncio
from copy import deepcopy
from unittest.mock import AsyncMock

import httpx
import jsonschema
import pytest
from fastapi import FastAPI

import app.core.mcp as module
from app.core import Publisher


@pytest.mark.asyncio
async def test_full_application_shared_and_recursive_schema_guards(monkeypatch):
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    import app.api as api

    monkeypatch.setenv("AUTO_MAS_ENABLE_MCP", "1")
    monkeypatch.setattr(Publisher, "send", AsyncMock(return_value=False))
    service = module.McpService()
    app = FastAPI()
    for name in api.__all__:
        app.include_router(getattr(api, name))
    try:
        service.start(app)
        await asyncio.wait_for(asyncio.shield(service._task), timeout=10)
        assert service.status().state == "ready"
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://localhost"
        ) as http:
            async with streamable_http_client(
                "http://localhost/mcp", http_client=http
            ) as streams:
                async with ClientSession(streams[0], streams[1]) as session:
                    await session.initialize()
                    tools = {
                        tool.name: tool for tool in (await session.list_tools()).tools
                    }
        assert set(tools) == set(module.MCP_INCLUDED_OPERATIONS)
        assert set(service._instance.operation_map) == set(tools)
        assert "get_mcp_status_api_core_mcp_status_get" not in tools
        assert "retry_mcp_api_core_mcp_retry_post" not in tools
        assert (
            "taskId"
            in tools["get_task_status_api_dispatch_task__task_id__get"].description
        )
        plan = tools["update_plan_api_plan_update_post"].inputSchema
        assert set(plan["required"]) == {"planId", "data"}
        day = {"Key": {"SanityTaskType": "Essence", "AutoEssenceMenu": None}}
        data = {"ALL": day, "Day31": day}
        jsonschema.validate(instance={"planId": "plan", "data": data}, schema=plan)
        # data 还接受通用插件对象，单独检查具体分支，避免它掩盖专项约束丢失。
        maaend = next(
            branch
            for branch in plan["properties"]["data"]["anyOf"]
            if branch.get("title") == "MaaEndPlanConfigInput"
        )
        for slot in ("ALL", "Day31"):
            options = maaend["properties"][slot]["anyOf"]
            fields = next(
                item["properties"] for item in options if "properties" in item
            )
            assert {"$ref": "#/$defs/MaaEndAutoEssencePlanKey"} in fields["Key"][
                "anyOf"
            ]
        schema = {**maaend, "$defs": plan["$defs"]}
        jsonschema.validate(instance=data, schema=schema)
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(
                instance={"Day31": {"Key": {"SanityTaskType": "?"}}}, schema=schema
            )

        arguments = {
            "mode": "AutoProxy",
            "tasks": {
                "0": {
                    "uid": "queue",
                    "children": {
                        "0": {
                            "uid": "script",
                            "children": {
                                "0": {
                                    "uid": "account",
                                    "params": {"values": [[None, True, {"count": 1}]]},
                                }
                            },
                        }
                    },
                }
            },
        }
        schema = tools["add_task_api_dispatch_start_post"].inputSchema
        jsonschema.validate(instance=arguments, schema=schema)
        invalid = deepcopy(arguments)
        invalid["tasks"]["0"]["children"]["0"]["children"]["0"]["uid"] = 1
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(instance=invalid, schema=schema)
    finally:
        await service.shutdown()


@pytest.mark.asyncio
async def test_hidden_plugin_alias_does_not_block_mcp_startup(monkeypatch):
    from fastapi import APIRouter
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    from app.plugin.calls import CallGate
    from app.plugin.http import HttpRegistry

    monkeypatch.setenv("AUTO_MAS_ENABLE_MCP", "1")
    monkeypatch.setenv("AUTO_MAS_MCP_WAIT_FOR_HOME", "0")
    monkeypatch.setattr(Publisher, "send", AsyncMock(return_value=False))
    monkeypatch.setattr(module, "MCP_INCLUDED_OPERATIONS", ())
    service = module.McpService()
    app = FastAPI()
    router = APIRouter()

    @router.get("/options", openapi_extra={"x-auto-mas-mcp": True})
    async def get_adapter_options() -> dict[str, list[str]]:
        return {"available": ["Win32"]}

    routes = APIRouter()
    routes.include_router(router, prefix="/api/scripts")
    routes.include_router(router, prefix="/api/plugin/adapter", include_in_schema=False)
    registry = HttpRegistry()
    registry.bind_app(app)
    registry.mount("adapter", [], router=routes, gate=CallGate())

    try:
        service.start(app)
        await asyncio.wait_for(asyncio.shield(service._task), timeout=10)
        status = service.status()
        assert status.state == "ready", status.error
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://localhost"
        ) as http:
            async with streamable_http_client(
                "http://localhost/mcp", http_client=http
            ) as streams:
                async with ClientSession(streams[0], streams[1]) as session:
                    await session.initialize()
                    tool_name = "get_adapter_options_api_scripts_options_get"
                    tools = (await session.list_tools()).tools
                    assert [tool.name for tool in tools] == [tool_name]
                    result = await session.call_tool(tool_name)
                    assert not result.isError and "Win32" in result.content[0].text
    finally:
        await service.shutdown()
