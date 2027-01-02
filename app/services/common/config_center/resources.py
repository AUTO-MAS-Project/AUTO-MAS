"""数据中心资源服务。分类、文件内容与公开前的隐私检查由调用方决定。"""

import json
from typing import Any
from urllib.parse import quote

from httpx import AsyncClient, HTTPError

from . import (
    API_BASE_URL,
    PROJECT_KEY,
    REQUEST_TIMEOUT,
    Config,
    ConfigCenter,
    ConfigCenterError,
)


async def _get_json(path: str, params: dict[str, str | int], limit: int) -> Any:
    """限制解压后的实际响应体积，避免异常响应被整份加载到内存。"""
    content = bytearray()
    try:
        async with AsyncClient(
            proxy=Config.proxy,
            follow_redirects=True,
            timeout=REQUEST_TIMEOUT,
        ) as client:
            async with client.stream(
                "GET", f"{API_BASE_URL}{path}", params=params
            ) as response:
                async for chunk in response.aiter_bytes():
                    if len(content) + len(chunk) > limit:
                        raise ConfigCenterError("数据中心响应体积超过上限")
                    content.extend(chunk)
    except HTTPError as exc:
        raise ConfigCenterError(
            f"无法连接AUTO-MAS 数据中心：{str(exc) or type(exc).__name__}",
            status_code=503,
        ) from exc

    try:
        payload = json.loads(content.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        if response.status_code == 200:
            raise ConfigCenterError(
                "AUTO-MAS 数据中心返回的内容不是有效的 JSON"
            ) from exc
        payload = None
    if response.status_code != 200:
        message = payload.get("message") if isinstance(payload, dict) else None
        raise ConfigCenterError(
            f"AUTO-MAS 数据中心请求失败：{message or response.status_code}",
            status_code=response.status_code,
        )
    return payload


async def list_public_files(
    *,
    category_key: str,
    page: int = 1,
    page_size: int = 20,
    keyword: str | None = None,
    max_bytes: int = 2 * 1024 * 1024,
) -> dict[str, Any]:
    """匿名浏览本项目指定分类的已发布文件。"""
    params: dict[str, str | int] = {
        "project_key": PROJECT_KEY,
        "category_key": category_key,
        "page": page,
        "page_size": page_size,
    }
    if keyword:
        params["keyword"] = keyword
    payload = await _get_json("/files", params, max_bytes)
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        raise ConfigCenterError("AUTO-MAS 数据中心返回的资源列表格式错误")
    return data


async def download_public_json(
    *,
    category_key: str,
    file_key: str,
    version_no: int | None = None,
    max_bytes: int = 2 * 1024 * 1024,
) -> Any:
    """下载公开 JSON 资源，不附加登录凭据。"""
    keys = (PROJECT_KEY, category_key, file_key)
    if any(not key or "/" in key or "\\" in key or key in {".", ".."} for key in keys):
        raise ConfigCenterError("无效的项目、分类或文件标识", status_code=400)
    path = "/".join(quote(key, safe="") for key in keys)
    params: dict[str, str | int] = {}
    if version_no is not None:
        params["version_no"] = version_no
    return await _get_json(f"/files/{path}/download", params, max_bytes)


async def list_my_files(
    *,
    category_key: str,
    page: int = 1,
    page_size: int = 20,
    keyword: str = "",
) -> dict[str, Any]:
    """只向调用方提供所选分类的本人资源。"""
    if not category_key.strip():
        raise ConfigCenterError("请选择资源分类", status_code=400)
    return await ConfigCenter.list_my_files(
        category_key=category_key, page=page, page_size=page_size, keyword=keyword
    )


async def publish_file(
    *,
    category_key: str,
    username: str,
    display_name: str,
    description: str,
    change_note: str,
    filename: str,
    content: bytes,
    content_type: str,
    file_id: int | None = None,
) -> dict[str, Any]:
    """提供资源 ID 时仅追加版本。身份必须与用户确认提交时相同。"""
    if not username or not category_key.strip():
        raise ConfigCenterError("请确认数据中心账号和资源分类", status_code=400)
    return await ConfigCenter.publish_file(
        username=username,
        category_key=category_key,
        display_name=display_name,
        description=description,
        change_note=change_note,
        filename=filename,
        content=content,
        content_type=content_type,
        file_id=file_id,
    )
