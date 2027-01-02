"""AUTO-MAS 应用数据版本迁移子系统。

- ``pipeline``: 纯标准库线性接力引擎（``VersionPipeline`` / ``DocumentPipeline``）。
- ``registry``: 用户数据总清单（``DATA_REGISTRY`` / ``DATA_DIRECTORIES``）。
- ``context``: 存储无关沙箱上下文（文档、SQLite、路径移动）。
- ``runner``: ``versions/000N_*.py`` 自动扫描、单链校验与原子执行器。
- ``legacy``: 已冻结的历史过程式迁移（``<= v2.5``），禁止继续新增未来版本逻辑。
"""

from .context import MigrationContext
from .pipeline import (
    KNOWN_DATA_VERSIONS,
    LATEST_DATA_VERSION,
    DocumentPipeline,
    MigrationError,
    UnsupportedFutureVersionError,
    VersionEdge,
    VersionPipeline,
    build_data_version_pipeline,
)
from .registry import (
    DATA_DIRECTORIES,
    DATA_REGISTRY,
    PLUGIN_REGISTRY_PIPELINE,
    QUEUE_PIPELINE,
    SETTING_PIPELINE,
    DataSpec,
    backup_paths,
    get_data_spec,
    unregistered_paths,
)
from .runner import (
    RevisionStore,
    SQLiteRevisionStore,
    VersionSpec,
    discover_versions,
    run_migrations,
    validate_version_ast,
)

__all__ = [
    "DATA_DIRECTORIES",
    "DATA_REGISTRY",
    "KNOWN_DATA_VERSIONS",
    "LATEST_DATA_VERSION",
    "PLUGIN_REGISTRY_PIPELINE",
    "QUEUE_PIPELINE",
    "SETTING_PIPELINE",
    "DataSpec",
    "DocumentPipeline",
    "MigrationContext",
    "MigrationError",
    "RevisionStore",
    "SQLiteRevisionStore",
    "UnsupportedFutureVersionError",
    "VersionEdge",
    "VersionPipeline",
    "VersionSpec",
    "backup_paths",
    "build_data_version_pipeline",
    "discover_versions",
    "get_data_spec",
    "run_migrations",
    "unregistered_paths",
    "validate_version_ast",
]
