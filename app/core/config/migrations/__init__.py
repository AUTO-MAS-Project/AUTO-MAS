"""AUTO-MAS 版本迁移子系统。

- ``pipeline``: 纯标准库线性接力迁移引擎（``VersionPipeline`` / ``DocumentPipeline``）。
- ``registry``: 用户数据总清单（``DATA_REGISTRY``），防漏迁、防漏备份。
- ``legacy``: 已冻结的历史过程式迁移（``<= v2.5``），禁止继续新增未来版本逻辑。
"""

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
    DATA_REGISTRY,
    PLUGIN_REGISTRY_PIPELINE,
    QUEUE_PIPELINE,
    SETTING_PIPELINE,
    DataSpec,
    backup_paths,
    get_data_spec,
    unregistered_paths,
)

__all__ = [
    "DATA_REGISTRY",
    "KNOWN_DATA_VERSIONS",
    "LATEST_DATA_VERSION",
    "PLUGIN_REGISTRY_PIPELINE",
    "QUEUE_PIPELINE",
    "SETTING_PIPELINE",
    "DataSpec",
    "DocumentPipeline",
    "MigrationError",
    "UnsupportedFutureVersionError",
    "VersionEdge",
    "VersionPipeline",
    "backup_paths",
    "build_data_version_pipeline",
    "get_data_spec",
    "unregistered_paths",
]
