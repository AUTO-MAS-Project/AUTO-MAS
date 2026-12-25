"""插件界面声明及其启用期间的静态资源快照。"""

from __future__ import annotations

import json
import re
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import quote
from uuid import uuid4

from starlette.responses import Response

from app.models.schema import FrontendSurfaceMount, PanelArtifactInfo, PanelBinding

if TYPE_CHECKING:
    from starlette.requests import Request

    from .calls import CallGate

_MIME_TYPES = {
    ".qml": "application/octet-stream",
    ".js": "text/javascript",
    ".css": "text/css",
    ".json": "application/json",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
}


_COMPONENT_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9:._-]{0,95}$")


def _relative_path(path: str) -> bool:
    return not re.search(r'[\\:%?#*"<>|\x00-\x1f\x7f]', path) and all(
        part not in ("", ".", "..") and not part.endswith((" ", "."))
        for part in path.split("/")
    )


def _linked(path: Path) -> bool:
    return path.is_symlink() or path.is_junction()


class MountedFrontend:
    """一次启用的面板声明和资源字节；HTTP 请求不再访问包目录。"""

    revision: str

    def __init__(self, gate: CallGate) -> None:
        self.gate = gate
        self.activation_id = uuid4().hex
        self.pages: dict[str, dict[str, PanelArtifactInfo]] = {}
        self.bindings: list[PanelBinding] = []
        self.diagnostics: list[str] = []
        self._assets: dict[str, tuple[str, bytes]] = {}

    @classmethod
    def load(
        cls,
        package: Path,
        name: str,
        script_key: str | None,
        plan_type: str | None,
        gate: CallGate,
        game: bool = False,
        tool: bool = False,
    ) -> MountedFrontend | None:
        root = package / "ui"
        manifest = root / "manifest.json"
        self = cls(gate)
        digest = sha256()
        try:
            if _linked(package) or _linked(root) or _linked(manifest):
                raise ValueError("UI 目录和清单不能使用链接")
            if not manifest.exists():
                return None
            raw = manifest.read_bytes()
            digest.update(len(raw).to_bytes(8, "big"))
            digest.update(raw)
            data = json.loads(raw)
            if (
                not isinstance(data, dict)
                or type(data.get("manifestVersion")) is not int
                or data["manifestVersion"] != 1
            ):
                raise ValueError("不支持的 manifestVersion")
            self._read_assets(root)
            self._read_pages(data.get("pages"), name)
            self._read_bindings(
                data.get("bindings"), name, script_key, plan_type, game, tool
            )
        except (OSError, ValueError, RecursionError) as error:
            self.diagnostics.append(f"manifest.json: {error}")

        for path, (_, content) in sorted(self._assets.items()):
            encoded = path.encode()
            digest.update(len(encoded).to_bytes(8, "big"))
            digest.update(encoded)
            digest.update(len(content).to_bytes(8, "big"))
            digest.update(content)
        self.revision = digest.hexdigest()[:16]
        return self

    def _read_assets(self, root: Path) -> None:
        def unavailable(error: OSError) -> None:
            self.diagnostics.append(f"资源读取失败: {error.filename}")

        static_root = root.resolve(strict=True)
        for directory, dirs, files in root.walk(on_error=unavailable):
            dirs[:] = sorted(d for d in dirs if not _linked(directory / d))
            for filename in sorted(files):
                file = directory / filename
                path = file.relative_to(root).as_posix()
                mime = _MIME_TYPES.get(file.suffix.lower())
                if (
                    not mime
                    or path.casefold() == "manifest.json"
                    or not _relative_path(path)
                ):
                    continue
                try:
                    if (
                        not _linked(file)
                        and file.is_file()
                        and file.resolve(strict=True) == static_root / path
                    ):
                        self._assets[path] = (mime, file.read_bytes())
                except OSError as error:
                    unavailable(error)

    def _read_pages(self, pages: object, name: str) -> None:
        comp_prefix = f"{name}:"
        if not isinstance(pages, dict):
            raise ValueError("pages 必须是对象")
        for page, clients in pages.items():
            if not page or not isinstance(clients, dict) or not clients:
                self.diagnostics.append(f"pages.{page}: 缺少页面 ID 或产物")
                continue
            for client, raw in clients.items():
                try:
                    if not client:
                        raise ValueError("入口不可用")
                    artifact = PanelArtifactInfo.model_validate(raw)
                    entry = artifact.entry
                    if client == "web":
                        if artifact.panelApi != 2:
                            raise ValueError("web 面板仅支持 panelApi=2")
                        if entry is None and not artifact.blueprint:
                            raise ValueError("web 面板须声明 entry 或非空 blueprint")
                        if entry is not None and (
                            not entry.endswith(".js") or entry not in self._assets
                        ):
                            raise ValueError("入口不可用")
                        for comp_name, comp in artifact.components.items():
                            if not _COMPONENT_NAME_RE.fullmatch(comp_name):
                                raise ValueError(f"非法组件名: {comp_name}")
                            if not comp_name.startswith(comp_prefix) or len(
                                comp_name
                            ) == len(comp_prefix):
                                raise ValueError(
                                    f"组件名必须以 {comp_prefix} 开头: {comp_name}"
                                )
                            if (
                                not comp_name.startswith(comp_prefix)
                                or len(comp_name) == len(comp_prefix)
                            ):
                                raise ValueError(
                                    f"组件名必须以 {comp_prefix} 开头: {comp_name}"
                                )
                            if (
                                not comp.entry.endswith(".js")
                                or comp.entry not in self._assets
                            ):
                                raise ValueError(f"组件资源不可用: {comp.entry}")
                        for node in artifact.blueprint:
                            if not _COMPONENT_NAME_RE.fullmatch(node.use):
                                raise ValueError(f"非法蓝图组件名: {node.use}")
                        for style in artifact.styles:
                            if not style.endswith(".css") or style not in self._assets:
                                raise ValueError(f"样式资源不可用: {style}")
                    else:
                        suffix = {"qt-quick": ".qml"}.get(client)
                        if (
                            not entry
                            or entry not in self._assets
                            or (suffix and not entry.endswith(suffix))
                        ):
                            raise ValueError("入口不可用")
                except ValueError as error:
                    self.diagnostics.append(f"pages.{page}.{client}: {error}")
                    continue
                self.pages.setdefault(page, {})[client] = artifact

    def _read_bindings(
        self,
        bindings: object,
        name: str,
        script_key: str | None,
        plan_type: str | None,
        game: bool,
        tool: bool,
    ) -> None:
        if not isinstance(bindings, list):
            raise ValueError("bindings 必须是数组")
        targets = {
            "settings": [{}],
            "extra": [{}],
            "notification": [{"channel": name}],
        }
        if game:
            targets["game"] = [{}]
        if tool:
            targets["tools"] = [{}]
        if script_key is not None:
            script = {"scriptType": script_key}
            for surface in ("script", "setup", "user"):
                targets[surface] = [script]
            targets["extra"].append(script)
        if plan_type is not None:
            plan = {"planType": plan_type}
            targets["plan"] = [plan]
            targets["extra"].append(plan)

        seen = set()
        for index, raw in enumerate(bindings):
            try:
                if isinstance(raw, dict) and "page" not in raw:
                    raw = {**raw, "page": raw.get("surface")}
                binding = PanelBinding.model_validate(raw)
                if binding.page not in self.pages:
                    raise ValueError("引用了不可用页面")
                surface = binding.surface
                claim = binding.model_dump(
                    exclude={"surface", "page"}, exclude_none=True
                )
                if claim not in targets.get(surface, []):
                    raise ValueError("目标未登记到本插件")
                target = (
                    surface,
                    binding.scriptType,
                    binding.planType,
                    binding.channel,
                    binding.page if surface == "extra" else None,
                )
                if target in seen:
                    raise ValueError("重复的入口绑定")
                seen.add(target)
                self.bindings.append(binding)
            except ValueError as error:
                self.diagnostics.append(f"bindings[{index}]: {error}")

    def surface_mount(self, *, name: str, page: str) -> FrontendSurfaceMount:
        """提供已通过校验的页面产物及其启用身份。"""
        return FrontendSurfaceMount(
            pluginName=name,
            pageId=page,
            revision=self.revision,
            activationId=self.activation_id,
            artifacts=self.pages[page],
        )

    def asset_response(
        self, *, revision: str, asset: str, prefix: str, request: Request
    ) -> Response:
        """仅返回当前修订的规范 URL，按资源类型附加隔离策略。"""
        if not self.bindings or revision != self.revision or asset not in self._assets:
            return Response(status_code=404)
        raw_path = request.scope.get("raw_path")
        canonical = f"{quote(prefix)}/ui/{revision}/{quote(asset)}".encode("ascii")
        if raw_path is not None and raw_path not in (
            canonical,
            quote(request.scope.get("root_path", "")).encode("ascii") + canonical,
        ):
            return Response(status_code=404)

        mime, content = self._assets[asset]
        headers = {
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "Cache-Control": "no-store",
        }
        if mime == "image/svg+xml":
            headers["Content-Security-Policy"] = "sandbox; default-src 'none'"
        return Response(content, media_type=mime, headers=headers)
