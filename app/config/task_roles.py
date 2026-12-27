"""任务配置字段的所有权。"""

from enum import Enum, auto


class TaskField(Enum):
    """由配置拥有者声明用途；任何声明都不能放宽既有锁与对象约束。"""

    INPUT = auto()
    RESULT = auto()
    PREPARED = auto()
    HOST = auto()
    BINDING = auto()
    DOCUMENT = auto()  # 私有文档由所有者指定用途，默认仅在准备阶段编辑。
