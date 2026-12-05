#   Copyright © 2025-2026 AUTO-MAS Team

#   This file is part of AUTO-MAS.

#   AUTO-MAS is free software: you can redistribute it and/or modify
#   it under the terms of the GNU Affero General Public License as
#   published by the Free Software Foundation, either version 3 of
#   the License, or (at your option) any later version.

#   AUTO-MAS is distributed in the hope that it will be useful,
#   but WITHOUT ANY WARRANTY; without even the implied warranty
#   of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See
#   the GNU Affero General Public License for more details.

#   You should have received a copy of the GNU Affero General Public License
#   along with AUTO-MAS. If not, see <https://www.gnu.org/licenses/>.


from pathlib import Path
from typing import Any, Callable, Mapping

from app.models.config import HSRConfig, HSRUserConfig
from app.models.task import UserItem
from app.utils import get_logger
from app.utils import io as _utils_io

from ..task_mapping import HSRTaskModule
from . import m7a_config as m7a
from .account_switch import HSRAccountSwitcher, build_platform_m7a_patch
from .log_detect import detect_weekly_completion, find_cloud_non_retryable_marker
from .m7a_paths import resolve_m7a_config_path, supports_retry_step
from .m7a_runtime import M7ARunner
from .run_model import (
    HSRNonRetryableTaskError,
    HSRPhase,
    HSRRetryableTaskError,
    HSRRunItem,
    external_result_failure_summary,
)
from .stage_runtime import (
    resolve_m7a_eow_stage,
    resolve_m7a_main_stage,
    resolve_m7a_ornament_stage,
)

logger = get_logger("HSR M7A 控制")

M7ACommand = tuple[str, tuple[str, ...], int]
"""一条三月七命令：命令名、跟在后面的参数、超时秒数。"""

M7A_WEEKLY_CURRENCY_WARS_STEP = "weekly_currencywars"
"""三月七完整运行里「货币战争积分奖励」这一步的编号。"""

M7A_WEEKLY_CURRENCY_WARS_MAX_MATCHES = 3
"""三月七周积分入口一次最多打的局数（``currency_wars.MAX_WEEKLY_MATCHES``）。"""


def _on_m7a_weekly_success(
    result: object,
    uid: str,
    user_name: str,
    module_name: str,
    module_key: str,
    queue_weekly_completion: Callable[[str, str, str], None],
    record_module_result: Callable[..., None],
) -> None:
    """M7A 差分宇宙 / 货币战争成功回调：先按日志判定再写完成态。"""

    completed, reason = detect_weekly_completion(result, "M7A", module_key)
    if not completed:
        record_module_result(
            user_id=uid,
            user_name=user_name,
            module_key=module_key,
            module_name=module_name,
            script="M7A",
            status="incomplete",
            reason=reason,
        )
        return
    record_module_result(
        user_id=uid,
        user_name=user_name,
        module_key=module_key,
        module_name=module_name,
        script="M7A",
        status="completed",
        reason=reason,
    )
    queue_weekly_completion(uid, user_name, module_name)


class HSRM7AControl:
    """M7A 执行项创建与 config.yaml patch 控制。"""

    def __init__(
        self,
        *,
        script_config: HSRConfig,
        account_switcher: HSRAccountSwitcher,
        append_log: Callable[[str], None],
        module_timeout_seconds: Callable[[str], int],
        queue_eow_completion: Callable[[str, str, bool, object, str], None],
        queue_weekly_completion: Callable[[str, str, str], None],
        record_module_result: Callable[..., None],
    ) -> None:
        self.script_config = script_config
        self._account_switcher = account_switcher
        self._append_log = append_log
        self._module_timeout_seconds = module_timeout_seconds
        self._queue_eow_completion = queue_eow_completion
        self._queue_weekly_completion = queue_weekly_completion
        self._record_module_result = record_module_result

    async def ensure_platform_ready(self) -> dict[str, Any]:
        """每个三月七模块进程前准备平台，返回本模块要叠加的平台 patch。

        云平台：确认本账号的云浏览器还活着，死了重起（三月七启动失败路径会按
        标记杀掉浏览器，重起后它会重新做登录态检查与排队），再把浏览器端口
        写进 patch——所以 patch 必须在这一步之后写。客户端平台只钉
        ``cloud_game_enable: False``，游戏由既有的守卫负责。
        """

        port: int | None = None
        if self._account_switcher.cloud:
            browser = await self._account_switcher.ensure_cloud_browser()
            port = browser.port
        return build_platform_m7a_patch(self.script_config, debug_port=port)

    async def run_m7a_command(
        self,
        m7a_runner: M7ARunner,
        user_name: str,
        module_name: str,
        command: str,
        timeout_seconds: int | None = None,
        extra_args: tuple[str, ...] = (),
    ):
        """执行一条 M7A 命令并同步调度台日志。"""

        await self._account_switcher.wait_before_external_script("M7A", user_name)
        run_command = command
        command = " ".join((command, *extra_args))
        self._append_log(f"账号「{user_name}」开始执行三月七{module_name}（{command}）")
        runtime = getattr(self._account_switcher, "runtime", None)
        if runtime is not None:
            runtime.cloud_self_browser_detected = False
        # 不带参数的命令照旧只传命令名。
        result = await m7a_runner.run_task(
            run_command,
            timeout=timeout_seconds or 600,
            **({"extra_args": extra_args} if extra_args else {}),
        )
        if runtime is not None and runtime.cloud_self_browser_detected:
            # 输出回调已终止了三月七；这不是云本身的问题，按普通失败补跑，
            # 补跑前 ensure_cloud_browser 会先清掉三月七自建的浏览器、重起 MAS 的。
            self._append_log(
                f"账号「{user_name}」三月七{module_name}（{command}）已终止：三月七试图自建浏览器"
            )
            raise HSRRetryableTaskError(
                f"账号「{user_name}」模块「{module_name}」三月七命令「{command}」："
                "三月七没找到 MAS 托管的云浏览器、试图自己新建，已终止，补跑前重新启动",
                result=result,
            )
        if getattr(result, "success", False):
            self._append_log(
                f"账号「{user_name}」三月七{module_name}（{command}）执行完成"
            )
        else:
            self._append_log(
                f"账号「{user_name}」三月七{module_name}（{command}）执行失败"
            )
            self._raise_if_cloud_non_retryable(result, user_name, module_name, command)
        return result

    def _raise_if_cloud_non_retryable(
        self, result: object, user_name: str, module_name: str, command: str
    ) -> None:
        """云平台下登录超时、排队超时、时长耗尽等失败补跑无用，直接判不可重试。"""

        if not self._account_switcher.cloud:
            return
        marker = find_cloud_non_retryable_marker(
            str(getattr(result, "output", "") or ""),
            str(getattr(result, "error", "") or ""),
        )
        if marker is None:
            return
        raise HSRNonRetryableTaskError(
            f"账号「{user_name}」模块「{module_name}」三月七命令「{command}」"
            f"云·星穹铁道失败（{marker}），不再补跑："
            f"{external_result_failure_summary(result)}",
            result=result,
        )

    @staticmethod
    def write_m7a_patch(
        config_path: Path,
        patch: dict,
        *,
        whitelist: frozenset[str] | None = None,
        deep_merge_keys: frozenset[str] | None = None,
        platform_patch: Mapping[str, Any] | None = None,
    ) -> None:
        """把 MAS 模板 patch 直接写入 M7A config.yaml。

        ``platform_patch`` 最后叠加，盖过模块 patch 里的 ``cloud_game_enable``。
        """

        effective_patch = m7a.with_disabled_finish_action(
            m7a.with_disabled_notifications(patch)
        )
        if platform_patch:
            effective_patch.update(platform_patch)
        effective_whitelist = (
            (whitelist if whitelist is not None else m7a.M7A_DAILY_PATCH_WHITELIST)
            | m7a.M7A_NOTIFICATION_PATCH_WHITELIST
            | m7a.M7A_FINISH_ACTION_PATCH_WHITELIST
            | m7a.M7A_PLATFORM_PATCH_WHITELIST
        )
        current_config = m7a.load_m7a_yaml(config_path.read_text(encoding="utf-8-sig"))
        if not isinstance(current_config, dict):
            raise ValueError(f"三月七 config.yaml 顶层必须是对象: {config_path}")
        effective_whitelist |= m7a.m7a_auto_patch_keys(current_config)
        patched_config = m7a.merge_whitelist(
            current_config,
            effective_patch,
            whitelist=effective_whitelist,
            deep_merge_keys=deep_merge_keys,
        )
        _utils_io.write_file(config_path, patched_config)
        logger.info(
            f"三月七 config.yaml 已写入 MAS 模板字段：{sorted(effective_patch.keys())}"
        )

    async def execute_m7a_daily(
        self,
        *,
        plan: Any,
        user_name: str,
        module: HSRTaskModule,
        m7a_path: str,
        m7a_runner: M7ARunner,
        daily_eow_enabled: bool,
        redeem_codes_enabled: bool = True,
        timeout_seconds: int | None = None,
    ):
        """执行 M7A Daily 模块（副本、开始日与托管覆盖读 ``plan``）。"""

        m7a_config_path = resolve_m7a_config_path(m7a_path)
        main_stage = resolve_m7a_main_stage(plan)
        platform_patch = await self.ensure_platform_ready()

        daily_patch = m7a.build_m7a_daily_patch(
            plan,
            daily_eow_enabled=daily_eow_enabled,
            main_stage=main_stage,
            eow_name=resolve_m7a_eow_stage(plan),
            script_config=self.script_config,
        )
        self.write_m7a_patch(
            m7a_config_path, daily_patch, platform_patch=platform_patch
        )
        last_result: object | None = None
        for command in module.m7a_tasks:
            result = await self.run_m7a_command(
                m7a_runner,
                user_name,
                module.name,
                command,
                timeout_seconds=timeout_seconds,
            )
            last_result = result
            if not result.success:
                raise HSRRetryableTaskError(
                    f"账号「{user_name}」模块「{module.name}」"
                    f"三月七命令「{command}」执行失败："
                    f"{external_result_failure_summary(result)}",
                    result=result,
                )

        return last_result

    def plan_currency_wars_commands(
        self, m7a_path: str, user_name: str, timeout_seconds: int
    ) -> list[M7ACommand]:
        """货币战争走三月七自己的周积分入口，旧版三月七退回单局命令。

        ``currencywars`` 只打一局、开打前不看本周积分；完整运行里的
        ``weekly_currencywars`` 步骤先读积分，满了不开局，没满最多打
        :data:`M7A_WEEKLY_CURRENCY_WARS_MAX_MATCHES` 局、积分不涨就停。
        单跑这一步要 ``routine --retry-step``，超时按局数放宽。
        """

        if supports_retry_step(m7a_path):
            return [
                (
                    "routine",
                    ("--retry-step", M7A_WEEKLY_CURRENCY_WARS_STEP),
                    timeout_seconds * M7A_WEEKLY_CURRENCY_WARS_MAX_MATCHES,
                )
            ]
        message = (
            f"账号「{user_name}」：三月七低于 v2026.11.25-beta 或读不到版本，"
            "货币战争只打一局、不先看本周积分，请更新三月七"
        )
        logger.warning(message)
        self._append_log(message)
        return [("currencywars", (), timeout_seconds)]

    def create_patched_item(
        self,
        *,
        user_item: UserItem,
        user_cfg: HSRUserConfig,
        user_name: str,
        uid: str,
        module: HSRTaskModule,
        phase: HSRPhase,
        m7a_path: str,
        m7a_runner: M7ARunner,
        patch: dict,
        whitelist: frozenset[str],
        commands: list[str],
        description: str,
        on_success: Callable[[object], None] | None = None,
        command_plan: Callable[[int], list[M7ACommand]] | None = None,
    ) -> HSRRunItem:
        """创建一个写入 M7A config.yaml patch 的队列项。

        ``command_plan`` 收到模块超时秒数，在运行时（patch 写入之后）给出
        实际要跑的命令，用来按三月七版本选命令；不给时逐条跑 ``commands``。
        """

        timeout_seconds = self._module_timeout_seconds(module.key)

        async def run_m7a_patched():
            m7a_config_path = resolve_m7a_config_path(m7a_path)
            if not m7a_config_path.exists():
                raise RuntimeError(f"三月七 config.yaml 不存在: {m7a_config_path}")

            platform_patch = await self.ensure_platform_ready()
            self.write_m7a_patch(
                m7a_config_path,
                patch,
                whitelist=whitelist,
                platform_patch=platform_patch,
            )
            planned: list[M7ACommand] = (
                command_plan(timeout_seconds)
                if command_plan is not None
                else [(command, (), timeout_seconds) for command in commands]
            )
            last_result: object | None = None
            for command, extra_args, command_timeout in planned:
                result = await self.run_m7a_command(
                    m7a_runner,
                    user_name,
                    module.name,
                    command,
                    timeout_seconds=command_timeout,
                    extra_args=extra_args,
                )
                last_result = result
                if not result.success:
                    return result
            return last_result

        return HSRRunItem(
            user_name=user_name,
            user_id=uid,
            phase=phase,
            module_key=module.key,
            module_name=module.name,
            script="M7A",
            description=description,
            run=run_m7a_patched,
            on_success=on_success,
        )

    def create_module_item(
        self,
        *,
        user_item: UserItem,
        user_cfg: HSRUserConfig,
        plan: Any,
        user_name: str,
        uid: str,
        module: HSRTaskModule,
        phase: HSRPhase,
        m7a_path: str,
        m7a_runner: M7ARunner,
        daily_eow_enabled: bool,
        redeem_codes_enabled: bool = True,
    ) -> HSRRunItem | None:
        """创建一个 M7A 模块队列项（副本与托管覆盖读 ``plan``）。"""

        timeout_seconds = self._module_timeout_seconds(module.key)

        if module.key == "Daily":
            daily_main_stage = resolve_m7a_main_stage(plan)

            async def run_m7a_daily():
                return await self.execute_m7a_daily(
                    plan=plan,
                    user_name=user_name,
                    module=module,
                    m7a_path=m7a_path,
                    m7a_runner=m7a_runner,
                    daily_eow_enabled=daily_eow_enabled,
                    timeout_seconds=timeout_seconds,
                )

            return HSRRunItem(
                user_name=user_name,
                user_id=uid,
                phase=phase,
                module_key=module.key,
                module_name=module.name,
                script="M7A",
                description=(
                    f"三月七 routine：主关卡={'已配置' if daily_main_stage else '使用原生动态配置'}，"
                    f"历战余响本周尝试={'是' if daily_eow_enabled else '否'}"
                ),
                run=run_m7a_daily,
                on_success=(
                    lambda result, uid=uid, user_name=user_name, daily_eow_enabled=daily_eow_enabled: (
                        self._queue_eow_completion(
                            uid,
                            user_name,
                            daily_eow_enabled,
                            result,
                            "M7A",
                        )
                    )
                ),
            )

        if module.key == "ReceiveRewards":
            return self.create_patched_item(
                user_item=user_item,
                user_cfg=user_cfg,
                user_name=user_name,
                uid=uid,
                module=module,
                phase=phase,
                m7a_path=m7a_path,
                m7a_runner=m7a_runner,
                patch=m7a.build_receive_rewards_patch(
                    plan,
                    script_config=self.script_config,
                    redeem_codes_enabled=redeem_codes_enabled,
                ),
                whitelist=m7a.M7A_RECEIVE_REWARDS_PATCH_WHITELIST,
                commands=list(module.m7a_tasks),
                description=f"三月七 routine：{module.description}",
            )

        if module.key == "DivergentUniverse":
            return self.create_patched_item(
                user_item=user_item,
                user_cfg=user_cfg,
                user_name=user_name,
                uid=uid,
                module=module,
                phase=phase,
                m7a_path=m7a_path,
                m7a_runner=m7a_runner,
                patch=m7a.build_divergent_universe_patch(
                    self.script_config,
                    plan,
                    ornament_stage_name=resolve_m7a_ornament_stage(plan),
                ),
                whitelist=m7a.M7A_COSMIC_STRIFE_PATCH_WHITELIST,
                commands=list(module.m7a_tasks),
                description=f"三月七 divergent：{module.description}",
                on_success=(
                    lambda result, uid=uid, user_name=user_name, module_name=module.name, module_key=module.key: (
                        _on_m7a_weekly_success(
                            result,
                            uid,
                            user_name,
                            module_name,
                            module_key,
                            self._queue_weekly_completion,
                            self._record_module_result,
                        )
                    )
                ),
            )

        if module.key == "CurrencyWars":
            return self.create_patched_item(
                user_item=user_item,
                user_cfg=user_cfg,
                user_name=user_name,
                uid=uid,
                module=module,
                phase=phase,
                m7a_path=m7a_path,
                m7a_runner=m7a_runner,
                patch=m7a.build_currency_wars_patch(
                    user_cfg,
                    ornament_stage_name=resolve_m7a_ornament_stage(plan),
                    script_config=self.script_config,
                    plan=plan,
                ),
                whitelist=m7a.M7A_COSMIC_STRIFE_PATCH_WHITELIST,
                commands=list(module.m7a_tasks),
                description=f"三月七货币战争周积分：{module.description}",
                command_plan=(
                    lambda timeout, m7a_path=m7a_path, user_name=user_name: (
                        self.plan_currency_wars_commands(m7a_path, user_name, timeout)
                    )
                ),
                on_success=(
                    lambda result, uid=uid, user_name=user_name, module_name=module.name, module_key=module.key: (
                        _on_m7a_weekly_success(
                            result,
                            uid,
                            user_name,
                            module_name,
                            module_key,
                            self._queue_weekly_completion,
                            self._record_module_result,
                        )
                    )
                ),
            )

        return None
