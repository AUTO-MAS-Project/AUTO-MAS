"""后端测试的配置持久化与应用目录隔离。"""

import os
import sys
from pathlib import Path

# 默认只收集宿主测试。真实配套批次必须显式指定 tests/plugin_acceptance。
collect_ignore = ["plugin_acceptance"]
pytest_plugins = ["tests.support.config_loopback"]

# 测试运行不写入仓库 debug/app.log，避免大量模拟故障淹没开发启动日志。
os.environ.setdefault("AUTO_MAS_DISABLE_FILE_LOG", "1")

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / "plugins/auto_mas_core/src"))

import pytest  # noqa: E402 - 插件源码路径须在加载测试依赖前登记。

from app.config import config_manager  # noqa: E402
from tests.support.windows_startup import isolated_windows_startup  # noqa: E402


@pytest.fixture(autouse=True)
def isolated_startup(monkeypatch):
    with isolated_windows_startup(monkeypatch):
        yield


@pytest.fixture(scope="session", autouse=True)
def isolated_macos_secrets(tmp_path_factory):
    """配置迁移等测试会启动全新解释器；子进程只能访问本轮的临时系统钥匙串。"""
    if sys.platform != "darwin":
        yield
        return
    import ctypes

    from app.utils.macos import secret

    path = tmp_path_factory.mktemp("keychain") / "tests.keychain-db"
    api = secret._security()
    pointer = ctypes.c_void_p
    api.SecKeychainCreate.argtypes = [
        ctypes.c_char_p,
        ctypes.c_uint32,
        pointer,
        ctypes.c_bool,
        pointer,
        ctypes.POINTER(pointer),
    ]
    api.SecKeychainCreate.restype = ctypes.c_int32
    api.SecKeychainDelete.argtypes = [pointer]
    api.SecKeychainDelete.restype = ctypes.c_int32
    password = os.urandom(32).hex().encode("ascii")
    keychain = pointer()
    status = api.SecKeychainCreate(
        os.fsencode(path), len(password), password, False, None, ctypes.byref(keychain)
    )
    if status:
        pytest.fail(f"无法建立临时钥匙串（OSStatus {status}）")
    try:
        with pytest.MonkeyPatch.context() as patch:
            patch.setenv("AUTO_MAS_KEYCHAIN_PATH", str(path))
            yield keychain
    finally:
        status = api.SecKeychainDelete(keychain)
        secret._core_foundation().CFRelease(keychain)
        if status:
            pytest.fail(f"无法移除临时钥匙串（OSStatus {status}）")


@pytest.fixture(autouse=True)
def isolated_config_roots():
    roots = dict(config_manager._roots)
    config_manager._roots.clear()
    yield
    handle = config_manager._save_handle
    if handle is not None and not handle.done() and not handle.get_loop().is_closed():
        handle.cancel()
    config_manager._save_handle = None
    config_manager._roots.clear()
    config_manager._roots.update(roots)


@pytest.fixture(autouse=True)
def isolated_resolution_cache(monkeypatch):
    """默认关闭解析结果磁盘缓存，避免测试之间通过持久化缓存相互影响。"""
    try:
        from app.core import Config

        monkeypatch.setattr(Config.setting.uv, "resolution_cache", False)
    except Exception:
        return


@pytest.fixture
def isolated_app_paths(tmp_path, monkeypatch):
    """为需要真实 Config 路径的测试隔离用户目录，保留源码及内置资源位置。"""
    from app.core import Config
    from app.plugin.runtime import discover

    monkeypatch.setattr(Config, "work_path", tmp_path)
    monkeypatch.setattr(Config, "install_path", tmp_path)
    for attribute, directory in {
        "config_path": "config",
        "cache_path": "cache",
        "state_path": "state",
        "backup_path": "backup",
        "temp_path": "temp",
        "data_path": "data",
        "debug_path": "debug",
        "history_path": "history",
        "script_path": "script",
        "plugins_path": "plugins",
    }.items():
        monkeypatch.setattr(Config, attribute, tmp_path / directory)
    monkeypatch.setattr(Config, "log_path", Config.debug_path / "app.log")
    monkeypatch.setattr(Config, "database_path", Config.data_path / "data.db")
    source_projects = discover._source_projects
    checkout_plugins = (root / "plugins").resolve()

    def isolated_projects():
        return {
            project
            for project in source_projects()
            if not project.is_relative_to(checkout_plugins)
            or project.name == "auto_mas_core"
        }

    monkeypatch.setattr(discover, "_source_projects", isolated_projects)
    for directory in (Config.config_path, Config.data_path, Config.debug_path):
        directory.mkdir(parents=True, exist_ok=True)
    return Config
