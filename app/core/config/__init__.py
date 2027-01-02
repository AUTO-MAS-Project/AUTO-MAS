"""Config 核心组件：实现位于本包，入口创建并持有全局单例。"""

from app.task.runtime.services import service as _runtime_service
from app.utils.common.startup_timing import startup_stage

with startup_stage("后端/配置管理模块导入"):
    from .manager import AppConfig


def _build_host_config() -> AppConfig:
    from app.utils.common.log_flow.runtime_env import set_catalog_provider

    config = AppConfig()
    set_catalog_provider(config.plugin_import_catalog)
    return config


with startup_stage("后端/配置单例构造"):
    Config = _runtime_service("config", _build_host_config)

__all__ = ["Config"]
