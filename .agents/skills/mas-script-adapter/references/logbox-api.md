# 日志采集与报告

`app.utils.log_box` 负责纯文本规则与增量结果，`app.utils.common.log.sources` 负责增量文件读取。启动脚本前建立偏移，轮转、完整行与截断交给文件源。时间戳由调用方传入，规则失败由调用方按实际业务处理。

专项固定本次运行的账号快照、词表和交付对象。收尾只交付一次，取消时等待已启动的采集和交付结束。结构化结果直接转换和校验，无需经过文本管道。通知报告由业务选择账号与结果，报告函数仅排版。

宿主日志判定回归见 `tests/task/test_general_log_verdict.py` 与 `tests/utils/test_log_signs.py`。MFW 引擎及其结果回归由 [AUTO-MAS-MaaFW](https://github.com/AUTO-MAS-Project/AUTO-MAS-MaaFW) 维护，其他专项行为在各自仓库验收。
