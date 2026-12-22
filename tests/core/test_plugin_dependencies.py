"""宿主锁定依赖读取与包索引候选顺序测试。"""

import pytest

from app.plugin import package_indexes
from app.plugin.runtime import host_metadata


@pytest.mark.asyncio
async def test_target_lock_uses_future_python_markers_and_rejects_stale_declarations():
    """读取锁文件不依赖目标解释器已安装，且不能混用其他依赖声明的锁文件。"""
    project = """[project]
name="auto-mas"
version="6.0.0"
requires-python=">=3.12"
dependencies=["marker-old; python_version < '3.13'", "marker-new; python_version >= '3.13'"]
"""
    lockfile = """version=1
revision=3
requires-python=">=3.12"
[[package]]
name="auto-mas"
version="6.0.0"
source={virtual="."}
dependencies=[{name="marker-old",marker="python_version < '3.13'"},{name="marker-new",marker="python_version >= '3.13'"}]
[package.metadata]
requires-dist=[{name="marker-old",marker="python_version < '3.13'"},{name="marker-new",marker="python_version >= '3.13'"}]
[[package]]
name="marker-old"
version="1.0"
source={registry="https://pypi.org/simple"}
[[package]]
name="marker-new"
version="2.0"
source={registry="https://pypi.org/simple"}
"""
    assert await host_metadata.locked_dependencies(
        project=project, lockfile=lockfile, python_version="3.13.2"
    ) == ["marker-new==2.0"]
    with pytest.raises(ValueError, match="依赖声明"):
        await host_metadata.locked_dependencies(
            project=project.replace("marker-new;", "other-package;"),
            lockfile=lockfile,
            python_version="3.13.2",
        )


def test_official_pypi_is_always_last_candidate(monkeypatch):
    """旧配置把官方源记为优先时也要跳过，避免回退到跨境慢源。"""
    from app.core import Config

    monkeypatch.setattr(
        Config.setting.uv, "preferred_mirror", package_indexes.OFFICIAL_MIRROR
    )
    candidates = package_indexes.candidates()
    assert candidates[0] == "https://mirrors.cloud.tencent.com/pypi/simple/"
    assert candidates[-1] == package_indexes.OFFICIAL_MIRROR
    assert candidates.count(package_indexes.OFFICIAL_MIRROR) == 1
