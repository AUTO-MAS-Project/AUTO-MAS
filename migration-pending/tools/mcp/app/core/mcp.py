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


"""MCP 可选服务：独立加载、状态发布、路由及资源所有权。"""

from __future__ import annotations

import asyncio
import importlib
import os
from collections.abc import Callable, Coroutine
from datetime import datetime, timezone
from time import perf_counter
from typing import TYPE_CHECKING, Any, Literal, TypeVar
from uuid import uuid4

from fastapi import FastAPI
from fastapi.routing import APIRoute

from app.models.schema import McpStatusData
from app.utils import get_logger

if TYPE_CHECKING:
    import httpx
    from fastapi_mcp import FastApiMCP

logger = get_logger("MCP 服务")
T = TypeVar("T")
MCP_SESSION_START_TIMEOUT = 5.0

# 操作与标签过滤在 fastapi-mcp 0.4.0 中取并集，因此只用操作白名单。
# 保留既有工具名；删除、清理、发布、登录和应用更新接口不自动暴露。
MCP_INCLUDED_OPERATIONS = (
    # 通用配置与试运行
    "add_script_api_scripts_add_post",
    "get_script_api_scripts_get_post",
    "update_script_api_scripts_update_post",
    "add_user_api_scripts_user_add_post",
    "get_user_api_scripts_user_get_post",
    "update_user_api_scripts_user_update_post",
    "get_plan_combox_api_info_combox_plan_post",
    "game_types_api_games_types_post",
    "get_games_api_games_get_post",
    "game_binding_options_api_games_binding_options_post",
    "add_plan_api_plan_add_post",
    "get_plan_api_plan_get_post",
    "update_plan_api_plan_update_post",
    "add_queue_api_queue_add_post",
    "get_queues_api_queue_get_post",
    "update_queue_api_queue_update_post",
    "add_item_api_queue_item_add_post",
    "get_item_api_queue_item_get_post",
    "update_item_api_queue_item_update_post",
    "reorder_item_api_queue_item_order_post",
    "add_time_set_api_queue_time_add_post",
    "get_time_set_api_queue_time_get_post",
    "update_time_set_api_queue_time_update_post",
    "reorder_time_set_api_queue_time_order_post",
    "get_task_runtime_snapshot_api_dispatch_runtime_snapshot_get",
    "get_task_status_api_dispatch_task__task_id__get",
    "add_task_api_dispatch_start_post",
    "stop_task_api_dispatch_stop_post",
    # 只读历史记录与编号详情，用于核对已结束的运行。
    "search_history_api_history_search_post",
    "get_history_detail_api_history_detail_post",
)


def _declared_tool_routes(app: FastAPI) -> tuple[APIRoute, ...]:
    return tuple(
        route
        for route in app.routes
        if isinstance(route, APIRoute)
        and route.include_in_schema
        and (route.openapi_extra or {}).get("x-auto-mas-mcp") is True
    )


def included_operations(app: FastAPI) -> tuple[str, ...]:
    """合并宿主白名单与当前挂载插件明确声明的工具，不自动暴露其他插件 API。"""
    return (
        *MCP_INCLUDED_OPERATIONS,
        *(
            route.operation_id or route.unique_id
            for route in _declared_tool_routes(app)
        ),
    )


def _tool_schema_app(app: FastAPI) -> FastAPI:
    """在事件循环内截取当前路由，供线程生成工具定义。"""
    operations = set(included_operations(app))
    schema_app = FastAPI(
        title=app.title,
        version=app.version,
        description=app.description,
        openapi_url=None,
        routes=[
            route
            for route in app.routes
            if isinstance(route, APIRoute)
            and (route.operation_id or route.unique_id) in operations
        ],
    )
    schema_app.openapi_version = app.openapi_version
    return schema_app


def _patch_fastapi_mcp_schema_references() -> None:
    """仅展开请求体外层，嵌套模型由 _localize_tool_schema 按工具去重。

    fastapi-mcp 0.4.0 读取请求体的 properties 和 required 生成参数。
    响应示例仍按原规则展开，遇到递归引用时停止，避免无限展开。
    需同时替换 utils 与 convert 两处按名绑定的引用；上游支持递归及引用复用后可移除。
    """
    import fastapi_mcp.openapi.convert as _fm_convert
    from fastapi_mcp.openapi import utils as _fm_utils

    def resolve_references(
        schema_part: dict[str, Any],
        reference_schema: dict[str, Any],
        _refs: frozenset[str] = frozenset(),
        *,
        _request_body: bool = False,
    ) -> dict[str, Any]:
        schema_part = schema_part.copy()
        ref = schema_part.get("$ref", "")
        if ref.startswith("#/components/schemas/") and ref not in _refs:
            model_name = ref.split("/")[-1]
            schema_part = {
                **reference_schema["components"]["schemas"][model_name],
                **schema_part,
            }
            schema_part.pop("$ref")
            _refs = _refs | {ref}
        for key, value in schema_part.items():
            # 转换器只消费 paths；不再把整张组件表及请求体中的重复字段逐一展开。
            if key == "components" and "openapi" in schema_part:
                continue
            if _request_body and key == "properties":
                continue
            if isinstance(value, dict):
                schema_part[key] = resolve_references(
                    value,
                    reference_schema,
                    _refs,
                    _request_body=_request_body
                    or (key == "requestBody" and "operationId" in schema_part),
                )
            elif isinstance(value, list):
                schema_part[key] = [
                    resolve_references(
                        item, reference_schema, _refs, _request_body=_request_body
                    )
                    if isinstance(item, dict)
                    else item
                    for item in value
                ]
        return schema_part

    _fm_utils.resolve_schema_references = resolve_references
    _fm_convert.resolve_schema_references = resolve_references


def _localize_tool_schema(
    schema: dict[str, Any], components: dict[str, Any]
) -> dict[str, Any]:
    """共享和递归模型在工具内只定义一次，单次引用不额外引入 $defs。"""
    definitions: dict[str, Any] = {}
    references: dict[str, list[dict[str, Any]]] = {}

    def rewrite(value: Any) -> Any:
        if isinstance(value, list):
            return [rewrite(item) for item in value]
        if not isinstance(value, dict):
            return value
        result = {key: rewrite(item) for key, item in value.items()}
        ref = result.get("$ref", "")
        if ref.startswith("#/components/schemas/"):
            model_name = ref.split("/")[-1]
            result["$ref"] = f"#/$defs/{model_name}"
            if model_name not in references:
                # 先登记再递归。定义按依赖在前的顺序写入，递归模型不会无限展开。
                references[model_name] = []
                definitions[model_name] = rewrite(components[model_name])
            references[model_name].append(result)
        return result

    result = rewrite(schema)
    # 单次引用就地展开，保留字段自身的说明与约束，避免简单工具反而变大。
    for name in list(definitions):
        if len(references[name]) == 1:
            field = references[name][0]
            field.pop("$ref")
            for key, value in definitions.pop(name).items():
                field.setdefault(key, value)
    if definitions:
        result["$defs"] = definitions
    return result


def _build_mcp(
    factory: Callable[..., FastApiMCP], schema_app: FastAPI, client: httpx.AsyncClient
) -> FastApiMCP:
    """只在线程里生成工具；HTTP 调用仍使用原应用。"""
    mcp = factory(
        schema_app,
        name="AUTO-MAS MCP",
        description=(
            "配置 AUTO-MAS 托管：创建托管并设置外部脚本安装路径，"
            "查询专项动态选项后创建并配置账号，按专项支持情况创建计划，"
            "建立队列、队列项和定时项，最后按需试运行。"
            "创建接口返回新 ID 和默认配置；修改时只提交需要变更的字段，"
            "并使用查询接口返回的真实 ID 与可选值。"
            "MFW/M9A/MSS 的安装目录通过 embedded/reimport 导入，"
            "用 preview 查询项目 controller/resource/task 后再配置账号。"
            "HSR 先查询 capabilities 和 managed-config；"
            "BetterGI、ZZZ-OD、奇想盒先查询任务目录与选项；"
            "OK-NTE 先查询配置 schema，BAAH 先查询已有配置文件名。"
            "保存后回读核对；检查业务 code，失败时不要猜测 ID、字段或选项。"
            "任务创建成功仅表示已受理，不代表脚本运行成功。"
            "运行快照只包含当前任务；任务结束后按 taskId 查任务状态取终态，"
            "更早的结果查历史索引中的 DONE/ERROR，没有匹配记录时不能判定成功。"
        ),
        describe_full_response_schema=False,
        describe_all_responses=False,
        # 生成说明使用路由视图，实际调用仍走原应用的中间件、依赖与状态。
        http_client=client,
        # 仅暴露通用配置与试运行能力；新增 HTTP 接口不会自动成为工具。
        # fastapi-mcp 的操作与标签过滤取并集，白名单不能再搭配标签过滤。
        include_operations=list(included_operations(schema_app)),
    )
    # fastapi-mcp 0.4.0 给联合类型补入单一 type，使可空字段拒绝 null。
    # 仅移除转换器新增的约束，保留 OpenAPI 自己声明的 type。
    components = schema_app.openapi().get("components", {}).get("schemas", {})
    body_routes = set()
    for tool in mcp.tools:
        operation = mcp.operation_map[tool.name]
        properties = tool.inputSchema["properties"]
        fields = {
            parameter["name"]: parameter.get("schema", {})
            for parameter in operation["parameters"]
        }
        request_body = operation["request_body"]
        body_schema = (
            request_body.get("content", {})
            .get("application/json", {})
            .get("schema", {})
        )
        fields.update(body_schema.get("properties", {}))
        for name, schema in fields.items():
            if "type" not in schema and any(
                key in schema for key in ("anyOf", "oneOf", "allOf", "$ref")
            ):
                properties[name].pop("type", None)
        tool.inputSchema = _localize_tool_schema(tool.inputSchema, components)
        if request_body.get("required") and body_schema.get("type") == "object":
            body_routes.add((operation["method"], operation["path"]))

    # 同版本还会把空参数转成无请求体。按原路由契约保留必需的 JSON 对象。
    # 上游同时修复这两项转换行为后可移除此处适配。
    original_request = mcp._request

    async def request_with_body(client, method, path, query, headers, body):
        if body is None and (method, path) in body_routes:
            body = {}
        return await original_request(
            client=client,
            method=method,
            path=path,
            query=query,
            headers=headers,
            body=body,
        )

    mcp._request = request_with_body
    return mcp


def _validate_mcp(
    mcp: FastApiMCP, operations: tuple[str, ...] = MCP_INCLUDED_OPERATIONS
) -> None:
    # 0.4.0 在工具清单为空时不会清空调用映射，仍需按实际清单收敛。
    tool_names = {tool.name for tool in mcp.tools}
    allowed = set(operations)
    missing_operations = allowed - tool_names
    if missing_operations:
        raise RuntimeError(
            f"MCP 白名单包含不存在的 operation: {sorted(missing_operations)}"
        )
    if tool_names - allowed:
        raise RuntimeError("MCP 工具包含未授权的 operation")
    mcp.operation_map = {
        name: operation
        for name, operation in mcp.operation_map.items()
        if name in tool_names
    }
    for tool in mcp.tools:
        if tool.name == "get_task_status_api_dispatch_task__task_id__get":
            tool.description = (tool.description or "") + (
                "\n\n按 taskId 单点查询一个任务：运行中返回 running，已结束返回"
                "success/error/cancelled 及结果文本与错误信息，不返回日志。"
                "code=404 表示该 id 既不在运行中，也不在最近完成的记录里，"
                "结果未知，不要判成功。"
            )
        elif tool.name == "search_history_api_history_search_post":
            tool.description = (tool.description or "") + (
                "\n\n用于查询已结束运行的结果，建议按运行日期使用 DAILY 模式。"
                "按账号、托管名称、记录编号及带偏移的时间核对 index 中的 status 与 message。"
                "success 表示成功，error 表示执行失败，skipped/cancelled 分别表示跳过/取消；存储错误不改变执行结论。可用 recordId 获取详情；该接口不按 taskId 精确检索，按 taskId 取终态请用任务状态查询；"
                "记录缺失或无法唯一对应时，结果仍未知，"
                "不能把任务从运行快照消失视为成功。"
            )


class McpService:
    """事件循环持有状态和资源；线程只执行串行的导入、构建与校验。"""

    def __init__(self) -> None:
        enabled = os.getenv("AUTO_MAS_ENABLE_MCP", "1") == "1"
        self._status = McpStatusData(
            enabled=enabled,
            environmentEnabled=enabled,
            state="pending" if enabled else "skipped",
            instanceId=uuid4().hex,
            runId=uuid4().hex,
            stage=None,
            startedAt=None,
            finishedAt=None,
            elapsedMs=0,
            toolCount=0,
            error=None,
            revision=0,
        )
        self._app: FastAPI | None = None
        self._wait_for_home = os.getenv("AUTO_MAS_MCP_WAIT_FOR_HOME", "0") == "1"
        self._home_painted = False
        self._task: asyncio.Task[None] | None = None
        self._closing = False
        self._shutdown_lock = asyncio.Lock()
        self._started_counter: float | None = None
        self._instance: FastApiMCP | None = None
        self._client: httpx.AsyncClient | None = None
        self._routes: list[Any] = []
        self._plugin_tool_routes: tuple[APIRoute, ...] = ()
        self._tool_refresh_lock = asyncio.Lock()

    def configure(self, *, enabled: bool) -> None:
        """必要配置就绪后固定本次启动策略，不触发加载。"""
        self._status.enabled = enabled and self._status.environmentEnabled
        self._status.state = "pending" if self._status.enabled else "skipped"
        self._status.revision += 1

    def status(self) -> McpStatusData:
        snapshot = self._status.model_copy()
        if self._started_counter is not None and snapshot.finishedAt is None:
            snapshot.elapsedMs = int((perf_counter() - self._started_counter) * 1000)
        return snapshot

    def start(self, app: FastAPI) -> bool:
        """主业务 ready 后登记应用；桌面端再等首页首帧，不等待实际加载。"""
        if self._closing or self._status.state != "pending" or self._task is not None:
            return False
        self._app = app
        if self._wait_for_home and not self._home_painted:
            return False
        return self._spawn()

    def notify_home_painted(self) -> None:
        """记住首页首帧信号；主业务与首帧都就绪后才加载，重复通知不重复启动。"""
        if self._closing:
            return
        self._home_painted = True
        if self._app is not None:
            self.start(self._app)

    def retry(self) -> bool:
        """仅允许已完成清理的失败尝试重试；受理与 ready 是两个结果。"""
        if (
            self._closing
            or self._status.state != "failed"
            or self._task is None
            or not self._task.done()
        ):
            return False
        self._status.runId = uuid4().hex
        return self._spawn()

    def _spawn(self) -> bool:
        self._started_counter = perf_counter()
        self._status.startedAt = datetime.now(timezone.utc)
        self._status.finishedAt = None
        self._status.elapsedMs = 0
        self._status.error = None
        self._status.toolCount = 0
        self._status.state = "running"
        self._status.stage = "importing"
        self._status.revision += 1
        self._task = asyncio.create_task(self._load(), name="mcp-load")
        if self._task is None:
            self._closing = True
            self._finish("cancelled")
            return False
        return True

    def _check_open(self) -> None:
        if self._closing:
            raise asyncio.CancelledError

    async def _in_thread(self, function: Callable[..., T], *args: Any) -> T:
        # 取消 to_thread 的等待者不会停止线程。保留并等待它，接回构建结果以便清理；
        # 关闭标记使结果只能回收，不能挂载，也不能与重试并发。
        worker = asyncio.create_task(asyncio.to_thread(function, *args))
        while True:
            try:
                return await asyncio.shield(worker)
            except asyncio.CancelledError:
                self._closing = True
                if worker.cancelled():
                    raise

    async def _publish(self) -> None:
        from app.core import Publisher
        from app.core.ws import protocol

        try:
            async with asyncio.timeout(1):
                await Publisher.send(
                    id=protocol.ID_MCP,
                    type=protocol.MCP_STATUS_UPDATED,
                    data=self.status(),
                )
        except Exception:
            logger.opt(exception=True).debug("MCP 状态推送失败，客户端可重新读取快照")

    async def _stage(
        self, stage: Literal["building", "validating", "mounting"]
    ) -> None:
        self._check_open()
        self._status.stage = stage
        self._status.revision += 1
        logger.info(f"MCP 加载阶段: {stage}，已耗时 {self.status().elapsedMs} ms")
        await self._publish()
        self._check_open()

    def _finish(self, state: Literal["ready", "failed", "cancelled"]) -> None:
        self._status.elapsedMs = self.status().elapsedMs
        self._status.finishedAt = datetime.now(timezone.utc)
        self._status.state = state
        self._status.revision += 1

    async def _load(self) -> None:
        try:
            await self._publish()
            self._check_open()
            # 唯一加载流程串行导入，禁用时不会到达这里。
            package = await self._in_thread(importlib.import_module, "fastapi_mcp")
            self._check_open()
            from app.services.common import telemetry

            telemetry.enable_mcp_integration()
            await self._stage("building")
            import httpx

            app = self._app
            assert app is not None
            plugin_tool_routes = _declared_tool_routes(app)
            schema_app = _tool_schema_app(app)
            self._client = httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
                base_url="http://apiserver",
                timeout=10.0,
            )
            _patch_fastapi_mcp_schema_references()
            self._instance = await self._in_thread(
                _build_mcp, package.FastApiMCP, schema_app, self._client
            )
            self._check_open()
            await self._stage("validating")
            await self._in_thread(
                _validate_mcp, self._instance, included_operations(schema_app)
            )
            self._check_open()
            await self._stage("mounting")
            # mount_http 是同步操作；记录本次新增路由，即使部分挂载失败也能精确撤回。
            # 挂载与提交之间不 await，其他请求不会看见半完成的路由。
            previous = {id(route) for route in app.routes}
            try:
                self._instance.mount_http(router=app)
            finally:
                self._routes = [
                    route for route in app.routes if id(route) not in previous
                ]
            await self._ensure_session_ready()
            self._check_open()
            from starlette.responses import JSONResponse

            # 已匹配但尚未进入端点的请求也要检查关闭标记，防止收尾后重建会话管理器。
            for route in self._routes:
                original = route.app

                async def available(scope, receive, send, endpoint=original):
                    if not self._closing and scope["method"] == "POST":
                        await self._refresh_plugin_tools(app)
                    if not self._closing and not self._session_running():
                        try:
                            await self._ensure_session_ready()
                        except Exception:
                            logger.exception("MCP 会话管理器启动失败")
                            await JSONResponse(
                                {"detail": "MCP session manager unavailable"},
                                status_code=503,
                            )(scope, receive, send)
                            return
                    if self._closing:
                        await JSONResponse(
                            {"detail": "MCP service is closing"}, status_code=503
                        )(scope, receive, send)
                    else:
                        await endpoint(scope, receive, send)

                route.app = available
            self._plugin_tool_routes = plugin_tool_routes
            self._status.toolCount = len(self._instance.tools)
            self._finish("ready")
            logger.info(
                f"MCP 服务已挂载，共 {self._status.toolCount} 个工具，耗时 {self._status.elapsedMs} ms"
            )
        except asyncio.CancelledError:
            self._finish("cancelled")
        except Exception:
            logger.exception(f"MCP 加载失败: {self._status.stage}")
            match self._status.stage:
                case "importing":
                    self._status.error = "import_failed"
                case "building":
                    self._status.error = "build_failed"
                case "validating":
                    self._status.error = "validation_failed"
                case "mounting":
                    self._status.error = "mount_failed"
            self._finish("cancelled" if self._closing else "failed")
        finally:
            if self._status.state != "ready":
                try:
                    await self._release()
                except Exception:
                    # 资源所有权不确定时禁用重试，不能再创建一份有冲突的实例。
                    self._closing = True
                    self._status.error = "cleanup_failed"
                    self._status.revision += 1
                    logger.exception("MCP 资源清理失败，已禁止再次加载")
            await self._publish()

    def _session_running(self) -> bool:
        instance = self._instance
        transport = instance._http_transport if instance is not None else None
        if transport is None:
            return False
        manager, task = transport._session_manager, transport._manager_task
        return (
            manager is not None
            and manager._task_group is not None
            and task is not None
            and not task.done()
        )

    async def _ensure_session_ready(self) -> None:
        """启动会话管理器并等到任务组就绪；fastapi-mcp 只等待固定 0.1 秒。"""
        instance = self._instance
        assert instance is not None
        transport = instance._http_transport
        assert transport is not None
        async with transport._startup_lock:
            task = transport._manager_task
            if transport._manager_started and task is not None and task.done():
                # 已退出的管理器无法复用，复位后由下方重新启动。
                await transport.shutdown()
        if self._closing:
            return
        await transport._ensure_session_manager_started()
        async with asyncio.timeout(MCP_SESSION_START_TIMEOUT):
            while not self._closing:
                task = transport._manager_task
                if task is not None and task.done():
                    exc = None if task.cancelled() else task.exception()
                    raise RuntimeError("MCP 会话管理器启动后立即退出") from exc
                manager = transport._session_manager
                if manager is not None and manager._task_group is not None:
                    return
                await asyncio.sleep(0.01)

    async def _refresh_plugin_tools(self, app: FastAPI) -> None:
        """插件启停后刷新工具定义，沿用当前连接和请求转发客户端。"""
        if _declared_tool_routes(app) == self._plugin_tool_routes:
            return
        async with self._tool_refresh_lock:
            routes = _declared_tool_routes(app)
            instance, client = self._instance, self._client
            if self._closing or routes == self._plugin_tool_routes:
                return
            if instance is None or client is None:
                return
            schema_app = _tool_schema_app(app)

            def build() -> FastApiMCP:
                updated = _build_mcp(type(instance), schema_app, client)
                _validate_mcp(updated, included_operations(schema_app))
                return updated

            try:
                updated = await asyncio.to_thread(build)
            except Exception:
                logger.opt(exception=True).warning("刷新插件 MCP 工具失败")
                return
            if self._closing or _declared_tool_routes(app) != routes:
                return
            # 现有会话每次从实例读取工具和操作表，替换定义时无需重新挂载服务。
            instance.tools = updated.tools
            instance.operation_map = updated.operation_map
            instance._request = updated._request
            self._plugin_tool_routes = routes
            self._status.toolCount = len(updated.tools)
            self._status.revision += 1

    async def _release(self) -> None:
        self._plugin_tool_routes = ()
        if self._app is not None and self._routes:
            owned = {id(route) for route in self._routes}
            self._app.router.routes[:] = [
                route for route in self._app.routes if id(route) not in owned
            ]
            self._routes.clear()
        try:
            if self._instance is not None:
                transport = self._instance._http_transport
                if transport is not None:
                    # 与首个请求的惰性启动串行，避免 shutdown 后又启动会话管理器。
                    async with transport._startup_lock:
                        await transport.shutdown()
                self._instance = None
        finally:
            if self._client is not None:
                await self._client.aclose()
                self._client = None

    def shutdown(self) -> Coroutine[Any, Any, None]:
        """调用时立即封禁新加载；返回等待线程和资源回收的协程。"""
        self._closing = True
        return self._shutdown()

    async def _shutdown(self) -> None:
        async with self._shutdown_lock:
            if self._task is not None:
                try:
                    await asyncio.shield(self._task)
                except asyncio.CancelledError:
                    if not self._task.cancelled():
                        raise
            await self._release()
            if self._status.state not in {"skipped", "cancelled"}:
                self._finish("cancelled")
                await self._publish()


MCP = McpService()
