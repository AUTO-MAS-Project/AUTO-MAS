"""AUTO-MAS 应用数据版本迁移子系统（基于官方 Alembic）。

- ``alembic.ini`` / ``env.py`` / ``script.py.mako`` / ``versions/``: 官方标准 Alembic 布局。
- ``registry``: 用户数据路径清单（``DATA_REGISTRY`` / ``DATA_DIRECTORIES``）。
- ``legacy``: 已冻结的历史过程式迁移（``<= v2.5``），禁止新增未来版本逻辑。
"""

from .registry import (
    DATA_DIRECTORIES,
    DATA_REGISTRY,
    DataSpec,
    backup_paths,
    get_data_spec,
    unregistered_paths,
)

__all__ = [
    "DATA_DIRECTORIES",
    "DATA_REGISTRY",
    "DataSpec",
    "backup_paths",
    "get_data_spec",
    "unregistered_paths",
]
