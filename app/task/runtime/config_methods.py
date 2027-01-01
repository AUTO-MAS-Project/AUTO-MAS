"""任务配置代理允许转发的集合和事务内调用。"""

COLLECTION_METHODS = (
    "add",
    "remove",
    "set_order",
    "add_type",
    "remove_type",
    "reload_type",
    "replace_type",
)
TRANSACTION_SERVICES = frozenset(
    {
        "notice",
        "maintenance",
        "user_history",
        "record_history",
        "local_notice",
        "notify_targets",
        "statistics",
        "notify",
        "proxy_result",
    }
)
