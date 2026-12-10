"""OK-NTE 节点日志采集参数（log_box 实例的喂参方）

OK-NTE 专项作为 log_box 的一个实例：本模块只提供参数（日志路径、规则、后置
处理器），文本内核只匹配规则和执行处理器；读取、账号归属和交付由专项负责。

规则说明（从 ok-nte 源码 `src/tasks/daily/DailyRoutineTask.py` 推导，与
working/logs/ok-script.log 实际输出吻合，无需前置翻译——日志文本已是中文）：

- 节点级成功/失败：`DailyRoutineTask:任务完成: 节点` / `任务失败: 节点`，
  由 `_execute_routine_item` 对每个已启用的日常子任务直接落日志，节点名即
  success/failed 列表里的中文名。
- 跳过列表：收尾 `_print_result()` 统一输出
  `info_set skipped ['节点', ...]`（含互斥组里被排挤的项与禁用项）。
- 整体异常兜底：`run()` 的 except 分支额外打 `info_set 当前失败任务` 并
  `log_error("DailyRoutineTask error", err)`，随后 `_print_result()`；对应
  节点已由「任务失败:」行体现，这里不再单独加规则。
- 体力追踪：耗体任务（异象界域/异象追猎）开始时经 `BaseNTETask.get_stamina()`
  落「当前体力」，随后按可用体力与目标折算刷把数——异象界域打「双倍次数/单倍
  次数」（单把 40 体，双倍一把按 2 把计），异象追猎收尾直接给「共计消耗体力」
  （成功次数 × 单把 60 体）。每个耗体任务开始时都会重读一次当前体力，故最后读
  到的「当前体力」已包含此前全部消耗，减去其后刷本消耗即最终剩余体力。

规则产出「状态标记」，最终状态由 oknte_resolve 后处理解析并聚合：
  - "✅ 成功: 节点" = 成功
  - "⏭ 跳过: 节点" = 跳过（如互斥组未选中项）
  - "❌ 失败: 节点" = 失败
  - "ACTIVITY_CLAIMED" = 本任务段的活跃度奖励已领取，日常领取成功时附加「（当日已领取）」
状态优先级 失败 > 跳过 > 成功；节点顺序按最后一次出现排列。体力相关行
（CUR/UNITS/CONSUME 标记）不进入节点聚合，resolve 据此追加一行「⚡ 剩余体力」。
"""

import ast
import re

from app.utils import LOG_TYPE_NORMAL

# 异象界域单把消耗体力（上游 AnomalyTask.TASK_COST）；异象追猎消耗直接用日志
# 的「共计消耗体力」，无需本常量
_ANOMALY_TASK_COST = 40

DAILY_CLAIM_ACTIVITY_CLAIMED = "DailyClaimTask:活跃度奖励已领取"
# 节点行保留原名，info_set 列表会翻译；两种名称属于同一领取任务。
DAILY_CLAIM_NODES = ("日常领取", "Daily Claim")

# 推送规则：(匹配正则, 提取表达式 [, 日志类型, 检测点])；匹配与提取均在原始日志行。
# 顺序敏感：失败/成功/跳过/体力标记各自独立成行，聚合顺序由后处理器保持执行序。
OKNTE_PUSH_RULES: list[tuple[str, str] | tuple[str, str, str, str]] = [
    (r"DailyRoutineTask:开始执行日常任务", r'"ROUTINE_START"'),
    (
        r"DailyRoutineTask:开始任务: (.+)",
        r'"TASK_START:" + $((?:DailyRoutineTask:开始任务: )(.+))',
    ),
    # 节点级状态（每个启用的日常子任务都会走到「任务完成」或「任务失败」）
    (r"任务完成: (.+)", r'"✅ 成功: " + $((?:任务完成: )(.+))'),
    (r"任务失败: (.+)", r'"❌ 失败: " + $((?:任务失败: )(.+))'),
    # 跳过列表：收尾 info_set skipped ['a', 'b']，解析为逐个「⏭ 跳过: 节点」
    (r"info_set skipped \[(.*)\]", r'"SKIP:" + $((?:info_set skipped \[)(.*)\])'),
    (
        DAILY_CLAIM_ACTIVITY_CLAIMED,
        r'"ACTIVITY_CLAIMED"',
        LOG_TYPE_NORMAL,
        "oknte.activity_already_claimed",
    ),
    # 体力追踪：当前体力 + 刷本实际消耗；resolve 按「最后当前体力 − 其后消耗」算剩余
    (r"当前体力 (\d+)", r'"CUR:" + $((?:当前体力 )(\d+))'),
    # 异象界域：双倍/单倍次数（两捕获组换行拼接为 D\nS）
    (
        r"双倍次数: (\d+), 单倍次数: (\d+)",
        r'"UNITS:" + $((?:双倍次数: )(\d+), 单倍次数: (\d+))',
    ),
    # 异象追猎：收尾直接给出实际消耗体力
    (r"共计消耗体力: (\d+)", r'"CONSUME:" + $((?:共计消耗体力: )(\d+))'),
]

# 状态优先级：失败 > 跳过 > 成功
_OKNTE_STATUS_RANK = {"✅ 成功": 1, "⏭ 跳过": 2, "❌ 失败": 3}


def _oknte_parse_skip_list(payload: str) -> list[str]:
    """把 `'A', 'B'` 这类 Python 列表字面量片段解析为节点名列表。"""
    try:
        value = ast.literal_eval(f"[{payload}]")
    except Exception:
        return []
    if not isinstance(value, list):
        return []
    return [str(item) for item in value if isinstance(item, str)]


def oknte_resolve(
    results: list[tuple[str, str, float | None]],
) -> list[tuple[str, str, float | None]]:
    """后处理：按节点解析最终状态（失败 > 跳过 > 成功），保持最后一次出现顺序

    输入/输出均为 ``(log_type, text, ts)`` 元组（与 log_box `_PostProcessor`
    契约一致），日志类型与采集时间戳随元组一并保留。任务段标记用于限定活跃度
    已领取的范围。SKIP 列表拆成逐个「⏭ 跳过: 节点」，体力标记 CUR/UNITS/CONSUME
    不参与节点聚合。每个耗体任务开始时都会重读「当前体力」，故最后读到的
    CUR 已包含此前全部消耗；减去其后刷本消耗（异象界域双倍/单倍次数折算、异象
    追猎实际消耗）即最终剩余体力，追加在报告末尾。体力不足以刷一把（< 单把消耗）
    时脚本直接退出，无消耗标记，剩余即最后一次 CUR。
    """
    order: list[str] = []
    states: dict[str, tuple[int, str]] = {}
    ts_of: dict[str, float | None] = {}
    cur_stamina: int | None = None
    consumed_after_cur: int = 0
    stamina_ts: float | None = 0.0
    task_start = ""
    activity_claimed = False

    def _mark(
        status: str, node: str, ts: float | None, *, already_claimed: bool = False
    ) -> None:
        rank = _OKNTE_STATUS_RANK[status]
        if node in states:
            order.remove(node)  # 移至末尾：保留最后一次出现顺序
        order.append(node)
        if rank >= states.get(node, (0, ""))[0]:
            label = f"{node}（当日已领取）" if already_claimed else node
            states[node] = (rank, f"{status}: {label}")
            ts_of[node] = ts

    for _, text, ts in results:
        m = re.match(r"^(✅ 成功|⏭ 跳过|❌ 失败): (.*)$", text)
        if m:
            status, node = m.groups()
            _mark(
                status,
                node,
                ts,
                already_claimed=(
                    status == "✅ 成功" and node == task_start and activity_claimed
                ),
            )
            task_start = ""
            activity_claimed = False
        elif text == "ROUTINE_START":
            task_start = ""
            activity_claimed = False
        elif text.startswith("TASK_START:"):
            task_start = text.removeprefix("TASK_START:")
            activity_claimed = False
        elif text == "ACTIVITY_CLAIMED":
            activity_claimed = task_start in DAILY_CLAIM_NODES
        elif text.startswith("SKIP:"):
            for node in _oknte_parse_skip_list(text[len("SKIP:") :]):
                _mark("⏭ 跳过", node, ts)
        elif text.startswith("CUR:"):
            try:
                cur_stamina = int(text[len("CUR:") :])
                # 新读数已包含此前全部消耗，之后只累计本次读数之后的刷本消耗
                consumed_after_cur = 0
                stamina_ts = ts
            except ValueError:
                pass
        elif text.startswith("UNITS:"):
            # 异象界域：双倍/单倍次数（换行拼接 D\\nS），消耗 = (双倍×2+单倍)×单把
            try:
                double, single = (int(x) for x in text[len("UNITS:") :].split("\n"))
            except ValueError:
                pass
            else:
                consumed_after_cur += (double * 2 + single) * _ANOMALY_TASK_COST
                stamina_ts = ts
        elif text.startswith("CONSUME:"):
            # 异象追猎：日志直接给出实际消耗体力
            try:
                consumed_after_cur += int(text[len("CONSUME:") :])
            except ValueError:
                pass
            else:
                stamina_ts = ts
        else:
            # 仅接受显式状态标记；未知文本不纳入报告，避免把意外的提取结果
            # 误判为成功（当前规则均输出显式标记，命中此处说明规则输出异常）
            continue

    result = [(LOG_TYPE_NORMAL, states[node][1], ts_of[node]) for node in order]
    # 规则均产出普通类型，节点级失败由文本「❌ 失败:」体现，不依赖逐条类型过滤。
    # 剩余体力 = 最后读到的当前体力 − 其后刷本消耗；无消耗（体力不足直接退出）时
    # 即最后一次当前体力。
    if cur_stamina is not None:
        remaining = max(cur_stamina - consumed_after_cur, 0)
        result.append((LOG_TYPE_NORMAL, f"⚡ 剩余体力: {remaining}", stamina_ts))
    return result


# 规则与归并仅处理文本；来源、失败提示和异步收尾由专项 AutoProxy 负责。
