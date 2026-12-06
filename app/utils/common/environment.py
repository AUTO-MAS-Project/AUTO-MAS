"""应用运行环境：只有显式 production 才启用生产行为。"""

import os
from functools import cache
from typing import Literal

ApplicationEnvironment = Literal["development", "production"]
PluginEnvPolicy = Literal["user", "dev"]


def get_application_environment() -> ApplicationEnvironment:
    """读取启动方传入的环境；独立启动和未知值均按开发环境处理。"""

    raw = os.getenv("AUTO_MAS_ENV", "").strip().lower()
    return "production" if raw == "production" else "development"


def is_development_environment() -> bool:
    """判断当前进程是否使用开发环境行为。"""

    return get_application_environment() == "development"


@cache
def get_plugin_env_policy() -> PluginEnvPolicy:
    """固定本进程的插件策略，和启动方传入的应用环境一致。"""
    return "dev" if is_development_environment() else "user"


def install_zzzod_for_development() -> bool:
    """开发环境可要求空白配置也安装测试插件。"""
    return is_development_environment() and os.getenv("AUTO_MAS_ZZZOD_ADAPTER") == "1"
