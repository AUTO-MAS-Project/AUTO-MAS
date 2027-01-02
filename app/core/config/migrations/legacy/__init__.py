"""已冻结的历史迁移逻辑（<= v2.5）。

本包只负责把旧版混装 YAML 与 v1.x/v2.x 历史数据一次性导入当前结构。
禁止再往本包新增未来版本迁移；所有新迁移须在 ``app.core.config.migrations.registry``
中使用 ``DocumentPipeline`` / ``VersionPipeline`` 以纯函数接力链（1 → 2 → 3）编写。
"""
