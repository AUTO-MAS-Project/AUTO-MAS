#   AUTO-MAS: A Multi-Script, Multi-Config Management and Automation Software
#   Copyright © 2024-2025 DLmaster361
#   Copyright © 2025-2026 AUTO-MAS Team

#   This file is part of AUTO-MAS.

#   AUTO-MAS is free software: you can redistribute it and/or modify
#   it under the terms of the GNU Affero General Public License as
#   published by the Free Software Foundation, either version 3 of
#   the License, or (at your option) any later version.

#   AUTO-MAS is distributed in the hope that it will be useful,
#   but WITHOUT ANY WARRANTY; without even the implied warranty of
#   MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
#   GNU Affero General Public License for more details.

#   You should have received a copy of the GNU Affero General Public License
#   along with AUTO-MAS. If not, see <https://www.gnu.org/licenses/>.

#   Contact: DLmaster_361@163.com


"""游戏社区签到 provider 注册、执行与结果格式化实现。"""

import time
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from typing import Awaitable, Callable, Protocol

import httpx

from app.core import Config
from app.tools.common.community.contracts import (
    COMMUNITY_SIGN_SUCCESS_STATUSES,
    CommunitySignResult,
)
from app.tools.common.community.credentials import (
    is_community_credential_configured,
    parse_community_credential,
    validate_community_credential,
)
from app.tools.common.community.http import create_community_client
from app.tools.common.community.results import build_skland_sign_results
from app.utils import format_exception_reason, get_logger
from app.utils.common.secret_format import is_stored_secret

logger = get_logger("游戏社区签到")

_system_time_checked_at = 0.0
_SYSTEM_TIME_CHECK_INTERVAL = 300.0
_SYSTEM_TIME_WARN_SECONDS = 300.0
_last_system_time_offset: float | None = None
_TAYGEDO_COMMUNITY_DETAIL_GAMES = frozenset(("幻塔社区", "异环社区", "塔吉多社区"))


class _TimeSource(Protocol):
    """社区时间校验所需的最小时间接口。"""

    def monotonic(self) -> float: ...

    def time(self) -> float: ...


@dataclass
class _CommunityProviderRun:
    """单个社区适配器的结果和需要回写的凭据。"""

    results: list[dict[str, object]]
    platforms: tuple[str, ...]
    credential_updates: dict[str, str] = field(default_factory=dict)


CredentialUpdateCallback = Callable[[str, str], Awaitable[None]]
ProviderRunner = Callable[
    [str, str, str, CredentialUpdateCallback | None],
    Awaitable[_CommunityProviderRun],
]
PlatformResolver = Callable[[str], tuple[str, ...]]
ErrorGameResolver = Callable[[str], str]


@dataclass(frozen=True)
class _CommunitySignProvider:
    """以配置字段驱动的社区签到适配器描述。"""

    token_field: str
    log_name: str
    runner: ProviderRunner
    resolve_platforms: PlatformResolver
    error_game: ErrorGameResolver


async def check_community_system_time(
    *, time_source: _TimeSource = time
) -> float | None:
    """检查系统时间偏差并提示用户，不阻断签到流程。

    复用社区 HTTPS 响应的 Date，时间源不可用时仅记录日志并返回 None，
    不缓存失败或沿用上次偏差；森空岛在适配器内另行校正自己的签名时间。

    Returns:
        本次测得的偏差绝对值（秒）；时间源不可用或返回无效数据时为 None。
    """
    global _last_system_time_offset, _system_time_checked_at
    now = time_source.monotonic()
    if (
        _last_system_time_offset is not None
        and now - _system_time_checked_at < _SYSTEM_TIME_CHECK_INTERVAL
    ):
        return _last_system_time_offset
    # 只有跑完的时间检查才写缓存。签到先结束时该任务会被取消，若取消前就已
    # 打点，接下来一个检查周期都会命中缓存并返回 None，偏差提示再也不出现。
    offset: float | None = None
    try:
        async with create_community_client(proxy=Config.proxy) as client:
            resp = await client.head(
                "https://zonai.skland.com/",
                headers={"Cache-Control": "no-cache"},
                timeout=5,
            )
        if int(resp.headers.get("Age", "0")) == 0:
            api_time = parsedate_to_datetime(resp.headers["Date"])
            if api_time.tzinfo is not None:
                offset = abs(api_time.timestamp() - time_source.time())
    except Exception as e:
        logger.debug(f"时间校准跳过: {e}")
    _last_system_time_offset = offset
    if offset is None:
        return None
    _system_time_checked_at = now
    if offset > _SYSTEM_TIME_WARN_SECONDS:
        logger.warning(
            f"系统时间与网络时间偏差约 {offset:.0f} 秒，部分平台签到可能失败，建议校准系统时间"
        )
    elif offset > 30:
        logger.info(f"系统时间偏差 {offset:.0f} 秒，在可接受范围内")
    return offset


def last_system_time_offset() -> float | None:
    """返回最近一次自检得到的系统时间偏差（秒）；未测到有效偏差时为 None。"""

    if time.monotonic() - _system_time_checked_at >= _SYSTEM_TIME_CHECK_INTERVAL:
        return None
    return _last_system_time_offset


def _empty_platform_result(
    *, account_name: str, account_uid: str, platform: str
) -> dict[str, object]:
    """为没有返回可签到角色的平台保留通知占位，不写入前端结果列表。"""

    return CommunitySignResult(
        account=account_name,
        account_uid=account_uid,
        game="",
        platform=platform,
        status="失败",
        reason="未获取到可签到角色",
        notification_only=True,
    ).to_legacy()


def _fixed_platforms(platform: str) -> PlatformResolver:
    return lambda _token: (platform,)


def _default_error_game(platform: str) -> str:
    return platform


def _cloud_genshin_error_game(_platform: str) -> str:
    return "云原神"


def _taygedo_error_game(platform: str) -> str:
    # 未完成凭据/上游校验时没有可靠的游戏 ID，不把结果猜成某一款游戏。
    return "塔吉多社区" if platform == "塔吉多" else "云异环"


def _resolve_taygedo_platforms(raw_token: str) -> tuple[str, ...]:
    """根据塔吉多凭据字段确定实际启用的社区。"""

    try:
        credential = parse_community_credential("TaygedoToken", raw_token)
    except Exception:
        return ("塔吉多",)

    platforms = []
    if credential.has_any(
        "refreshToken",
        "refresh_token",
        "accessToken",
        "access_token",
    ):
        platforms.append("塔吉多")
    if credential.has_any("cloudToken", "cloud_token") and credential.has_any(
        "cloudUserId", "cloud_user_id"
    ):
        platforms.append("云异环")
    return tuple(platforms) or ("塔吉多",)


async def _run_skland_provider(
    token: str,
    account_name: str,
    account_uid: str,
    on_credential_update: CredentialUpdateCallback | None = None,
) -> _CommunityProviderRun:
    from app.tools.common.community.providers.skland import skland_sign_in

    updated_token = ""

    async def capture_credential(value: str) -> None:
        nonlocal updated_token
        updated_token = str(value or "").strip()
        if updated_token and on_credential_update is not None:
            try:
                await on_credential_update("SklandToken", updated_token)
            except Exception as error:
                # 收尾 credential_updates 仍会重试，不能让回写故障掩盖签到结果。
                logger.warning(
                    f"[{account_name}] 森空岛凭据即时回写失败: {type(error).__name__}"
                )

    raw_result = await skland_sign_in(
        token,
        app_code="all",
        proxy=getattr(Config, "proxy", None),
        on_credential_update=capture_credential,
    )
    updates = {"SklandToken": updated_token} if updated_token else {}
    return _CommunityProviderRun(
        results=build_skland_sign_results(
            raw_result,
            account_name=account_name,
            account_uid=account_uid,
        ),
        platforms=("森空岛",),
        credential_updates=updates,
    )


async def _run_miyoushe_provider(
    token: str,
    account_name: str,
    account_uid: str,
    on_credential_update: CredentialUpdateCallback | None = None,
) -> _CommunityProviderRun:
    from app.tools.common.community.providers.miyoushe import (
        merge_miyoushe_cookie_update,
        miyoushe_sign_in,
    )

    updated_token = ""

    async def capture_credential(value: str) -> None:
        nonlocal updated_token
        candidate = str(value or "")
        if candidate:
            updated_token = merge_miyoushe_cookie_update(token, candidate)
            if updated_token and on_credential_update is not None:
                try:
                    await on_credential_update("MiyousheToken", updated_token)
                except Exception as error:
                    # 收尾 credential_updates 仍会重试，不能让回写故障掩盖签到结果。
                    logger.warning(f"米游社凭据即时回写失败: {type(error).__name__}")

    results = await miyoushe_sign_in(
        token,
        account_name=account_name,
        account_uid=account_uid,
        on_credential_update=capture_credential,
    )
    updates = {"MiyousheToken": updated_token} if updated_token else {}
    return _CommunityProviderRun(
        results=results,
        platforms=("米游社",),
        credential_updates=updates,
    )


async def _run_kuro_provider(
    token: str,
    _account_name: str,
    _account_uid: str,
    _on_credential_update: CredentialUpdateCallback | None = None,
) -> _CommunityProviderRun:
    from app.tools.common.community.providers.kuro import kuro_sign_in

    return _CommunityProviderRun(
        results=await kuro_sign_in(token),
        platforms=("库街区",),
    )


async def _run_cloud_genshin_provider(
    token: str,
    account_name: str,
    account_uid: str,
    _on_credential_update: CredentialUpdateCallback | None = None,
) -> _CommunityProviderRun:
    from app.tools.common.community.providers.cloud_genshin import cloud_genshin_sign_in

    return _CommunityProviderRun(
        results=await cloud_genshin_sign_in(
            token,
            account_name=account_name,
            account_uid=account_uid,
        ),
        platforms=("米游社",),
    )


async def _run_taygedo_provider(
    token: str,
    _account_name: str,
    _account_uid: str,
    on_credential_update: CredentialUpdateCallback | None = None,
) -> _CommunityProviderRun:
    from app.tools.common.community.providers.taygedo import (
        parse_taygedo_credential,
        serialize_taygedo_credential,
        sign_taygedo,
        validate_taygedo_credential,
    )

    validate_taygedo_credential(token)

    # 刷新结果由 provider 先聚合，再交给社区签到编排统一回写；这样既能
    # 接住上游轮换后的 refreshToken，也能让下一次调用优先复用当前 accessToken。
    updated_token = ""

    async def capture_credential(value: str) -> None:
        nonlocal updated_token
        updated_token = str(value or "").strip()
        if updated_token and on_credential_update is not None:
            # 塔吉多内部会在刷新返回后立即调用此回调；不要在这里吞掉异常，
            # 让 sign_taygedo 保留收尾兜底机会。
            await on_credential_update("TaygedoToken", updated_token)

    community_results, runtime_credential = await sign_taygedo(
        token,
        proxy=Config.proxy,
        on_credential_update=capture_credential,
    )
    # 云时长在登录凭据刷新之后才返回，收尾必须保存完整的最终快照。
    final_token = serialize_taygedo_credential(runtime_credential)
    if final_token != serialize_taygedo_credential(parse_taygedo_credential(token)):
        updated_token = final_token
    return _CommunityProviderRun(
        results=community_results,
        platforms=(),
        credential_updates={"TaygedoToken": updated_token} if updated_token else {},
    )


def get_community_sign_providers() -> tuple[_CommunitySignProvider, ...]:
    """返回按通知顺序排列的签到适配器注册表。"""

    return _COMMUNITY_SIGN_PROVIDERS


def get_community_token_field(platform: str) -> str:
    """从兼容签到注册表读取社区凭据字段。"""

    for provider in get_community_sign_providers():
        if provider.log_name == platform:
            return provider.token_field
    raise ValueError(f"{platform}社区凭据字段尚未登记")


_COMMUNITY_SIGN_PROVIDERS = (
    _CommunitySignProvider(
        token_field="SklandToken",
        log_name="森空岛",
        runner=_run_skland_provider,
        resolve_platforms=_fixed_platforms("森空岛"),
        error_game=_default_error_game,
    ),
    _CommunitySignProvider(
        token_field="MiyousheToken",
        log_name="米游社",
        runner=_run_miyoushe_provider,
        resolve_platforms=_fixed_platforms("米游社"),
        error_game=_default_error_game,
    ),
    _CommunitySignProvider(
        token_field="CloudGenshinToken",
        log_name="云原神",
        runner=_run_cloud_genshin_provider,
        resolve_platforms=_fixed_platforms("米游社"),
        error_game=_cloud_genshin_error_game,
    ),
    _CommunitySignProvider(
        token_field="KuroToken",
        log_name="库街区",
        runner=_run_kuro_provider,
        resolve_platforms=_fixed_platforms("库街区"),
        error_game=_default_error_game,
    ),
    _CommunitySignProvider(
        token_field="TaygedoToken",
        log_name="塔吉多",
        runner=_run_taygedo_provider,
        resolve_platforms=_resolve_taygedo_platforms,
        error_game=_taygedo_error_game,
    ),
)
COMMUNITY_TOKEN_FIELDS = tuple(
    provider.token_field for provider in _COMMUNITY_SIGN_PROVIDERS
)


# 快照只记录凭据来源，不保存凭据值或指纹。
CLOUD_COOKIE_ATTEMPT = "CloudGenshinToken:MiyousheToken"
CLOUD_STANDALONE_ATTEMPT = "CloudGenshinToken:standalone"


def cloud_genshin_attempt_key(uses_cookie: bool) -> str:
    return CLOUD_COOKIE_ATTEMPT if uses_cookie else CLOUD_STANDALONE_ATTEMPT


def read_community_token(account: object, field: str) -> str:
    """读取凭据字段，兼容旧版本尚未包含新增字段的账号对象。"""

    try:
        value = getattr(account.GameSignAccount, field)  # type: ignore[attr-defined]
    except (AttributeError, KeyError):
        return ""
    token = str(value or "").strip()
    # 旧 DPAPI 读不到时可能返回原密文。签到和便笺都不得把它发给上游。
    if is_stored_secret(token):
        raise ValueError("社区凭据无法读取")
    return token


def read_sign_token(account: object, field: str) -> str | None:
    """空字段返回空串，已配置但无法在本机解密的凭据返回 None。"""
    try:
        return read_community_token(account, field)
    except ValueError:
        return None


def has_community_credentials(account: object) -> bool:
    """判断账号是否至少配置一个已注册社区凭据。"""

    for token_field in COMMUNITY_TOKEN_FIELDS:
        token = read_sign_token(account, token_field)
        if token is None or is_community_credential_configured(token_field, token):
            return True
    return False


def _provider_error_results(
    provider: _CommunitySignProvider,
    *,
    platforms: tuple[str, ...],
    account_name: str,
    account_uid: str,
    reason: str,
    game: str | None = None,
) -> list[dict[str, object]]:
    return [
        CommunitySignResult(
            account=f"{account_name}/{platform}",
            account_uid=account_uid,
            game=game or provider.error_game(platform),
            platform=platform,
            status="失败",
            reason=reason,
        ).to_legacy()
        for platform in platforms
    ]


def _resolved_provider_platforms(
    provider: _CommunitySignProvider, token: str
) -> tuple[str, ...]:
    try:
        platforms = provider.resolve_platforms(token)
    except Exception as e:
        logger.debug(f"{provider.log_name} 凭据解析跳过: {e}")
        return ()
    return tuple(dict.fromkeys(platform for platform in platforms if platform))


def _decorate_provider_run(
    run: _CommunityProviderRun,
    *,
    fallback_platforms: tuple[str, ...],
    account_name: str,
    account_uid: str,
) -> _CommunityProviderRun:
    platforms = run.platforms or fallback_platforms
    normalized = []
    for raw_item in run.results:
        if not isinstance(raw_item, dict):
            continue
        normalized.append(
            CommunitySignResult.from_legacy(
                raw_item,
                fallback_account=account_name,
                fallback_uid=account_uid,
            ).to_legacy()
        )

    for platform in platforms:
        if not any(item.get("platform") == platform for item in normalized):
            normalized.append(
                _empty_platform_result(
                    account_name=account_name,
                    account_uid=account_uid,
                    platform=platform,
                )
            )

    return _CommunityProviderRun(
        results=normalized,
        platforms=platforms,
        credential_updates=dict(run.credential_updates),
    )


def _is_expected_provider_exception(error: Exception) -> bool:
    """判断可预期的凭据、上游或网络失败。"""

    if isinstance(
        error,
        (ValueError, httpx.HTTPError, TimeoutError, ConnectionError),
    ):
        return True
    if not isinstance(error, RuntimeError):
        return False

    message = str(error).lower()
    return any(
        hint in message
        for hint in (
            "token",
            "cookie",
            "凭据",
            "登录",
            "风控",
            "请求",
            "接口",
            "网络",
            "offline",
            "timeout",
            "timed out",
        )
    )


async def run_community_provider(
    provider: _CommunitySignProvider,
    token: str | None,
    *,
    account_name: str,
    account_uid: str,
    on_credential_update: CredentialUpdateCallback | None = None,
) -> _CommunityProviderRun:
    fallback_platforms = _resolved_provider_platforms(provider, token or "") or (
        provider.log_name,
    )
    logger.info(f"[{account_name}] 开始{provider.log_name}社区签到")
    credential_status = validate_community_credential(provider.token_field, token or "")
    if token is None or not credential_status.locally_valid:
        reason = (
            "社区凭据无法读取，请解锁凭据存储或重新填写"
            if token is None
            else credential_status.reason or f"{provider.log_name}凭据格式无效"
        )
        logger.warning(f"[{account_name}] {provider.log_name}凭据校验失败: {reason}")
        return _CommunityProviderRun(
            results=_provider_error_results(
                provider,
                platforms=fallback_platforms,
                account_name=account_name,
                account_uid=account_uid,
                reason=reason,
                game=f"{provider.log_name}凭据" if token is None else None,
            ),
            platforms=fallback_platforms,
        )
    try:
        if on_credential_update is None:
            # 保留第三方/历史适配器的三参数 runner 兼容性；内置社区 runner
            # 均支持第四个回写回调。
            run = await provider.runner(token, account_name, account_uid)  # type: ignore[call-arg]
        else:
            run = await provider.runner(
                token,
                account_name,
                account_uid,
                on_credential_update,
            )
    except Exception as e:
        expected = _is_expected_provider_exception(e)
        reason = format_exception_reason(
            e,
            stage=f"{provider.log_name}社区签到失败",
            include_message=expected,
        )
        if expected:
            logger.warning(f"[{account_name}] {reason}")
        else:
            logger.exception(f"{provider.log_name}社区签到程序异常")
        return _CommunityProviderRun(
            results=_provider_error_results(
                provider,
                platforms=fallback_platforms,
                account_name=account_name,
                account_uid=account_uid,
                reason=reason,
            ),
            platforms=fallback_platforms,
        )
    return _decorate_provider_run(
        run,
        fallback_platforms=fallback_platforms,
        account_name=account_name,
        account_uid=account_uid,
    )


def _displayed_provider_field(platform: str, game: str = "") -> str:
    # 历史快照与前端只保存展示字段。云原神和米游社共用平台，塔吉多也有云异环分组。
    if platform == "米游社" and game in ("云原神", "云原神凭据"):
        return "CloudGenshinToken"
    if platform == "云异环":
        return "TaygedoToken"
    for provider in get_community_sign_providers():
        if platform in (provider.log_name, provider.token_field.removesuffix("Token")):
            return provider.token_field
    return ""


def legacy_community_sign_attempts(
    result: dict[str, object],
) -> dict[str, dict[str, bool]]:
    """旧快照没有尝试记录，只恢复可见结果全部明确成功的账号和社区。"""
    completed: dict[tuple[str, str], bool] = {}
    for platform, groups in result.items():
        if not isinstance(groups, list):
            continue
        for group in groups:
            if not isinstance(group, dict):
                continue
            uid, games = group.get("account_uid"), group.get("games")
            if not isinstance(uid, str) or not uid or not isinstance(games, list):
                continue
            for item in games:
                if not isinstance(item, dict):
                    continue
                game = item.get("game")
                game = game.strip() if isinstance(game, str) else ""
                field = _displayed_provider_field(platform, game)
                if field:
                    key = (uid, field)
                    succeeded = (
                        game not in ("", "未知")
                        and item.get("status") in COMMUNITY_SIGN_SUCCESS_STATUSES
                    )
                    completed[key] = completed.get(key, True) and succeeded

    attempts: dict[str, dict[str, bool]] = {}
    for (uid, field), succeeded in completed.items():
        if succeeded:
            attempts.setdefault(uid, {})[field] = True
    return attempts


def clear_community_provider_results(
    existing: dict[str, list[dict[str, object]]], account_uid: str, fields: set[str]
) -> None:
    """清除该账号已重跑或已换绑社区的旧结果，保留共用展示分组的其他社区。"""
    for platform, groups in list(existing.items()):
        kept = []
        for group in groups:
            if group.get("account_uid") != account_uid:
                kept.append(group)
                continue
            games = group.get("games")
            if not isinstance(games, list) or not games:
                if _displayed_provider_field(platform) not in fields:
                    kept.append(group)
                continue
            remaining = [
                game
                for game in games
                if not isinstance(game, dict)
                or _displayed_provider_field(platform, str(game.get("game", "")))
                not in fields
            ]
            if remaining:
                kept.append({**group, "games": remaining})
        if kept:
            existing[platform] = kept
        else:
            del existing[platform]


def merge_community_sign_results(
    existing: dict[str, list[dict[str, object]]],
    formatted: dict[str, list[dict[str, object]]],
    replace: bool = False,
    *,
    raw_results: list[dict[str, object]] | None = None,
) -> dict[str, list[dict[str, object]]]:
    """按账号和本轮运行的社区更新结果。旧调用缺少社区信息时沿用按账号替换。"""
    if not existing:
        return formatted

    refreshed: dict[str, set[str]] = {}
    for item in raw_results or ():
        uid, field = item.get("account_uid"), item.get("_provider_field")
        if (
            isinstance(uid, str)
            and uid
            and isinstance(field, str)
            and field in COMMUNITY_TOKEN_FIELDS
        ):
            refreshed.setdefault(uid, set()).add(field)
    for uid, fields in refreshed.items():
        clear_community_provider_results(existing, uid, fields)

    for platform, accounts in formatted.items():
        groups = existing.setdefault(platform, [])
        for account in accounts:
            uid = account.get("account_uid")
            previous = next(
                (g for g in groups if uid and g.get("account_uid") == uid), None
            )
            if previous is not None:
                groups.remove(previous)
                kept, fresh = previous.get("games"), account.get("games")
                if (
                    isinstance(uid, str)
                    and uid in refreshed
                    and isinstance(kept, list)
                    and isinstance(fresh, list)
                ):
                    account = {**account, "games": [*kept, *fresh]}
            groups.append(account)

    return existing


def _is_taygedo_community_detail_result(item: dict[str, object]) -> bool:
    """判断是否为不应进入塔吉多游戏详情的社区级签到结果。"""

    return (
        str(item.get("platform") or "").strip() == "塔吉多"
        and str(item.get("game") or "").strip() in _TAYGEDO_COMMUNITY_DETAIL_GAMES
    )


def format_community_sign_results(
    results: list[dict[str, object]],
) -> dict[str, list[dict[str, object]]]:
    """将签到结果格式化为前端可展示的结构。

    按平台分组，平台内按账号 UID 聚合。塔吉多社区级签到仍会执行，
    但不作为游戏签到详情展示。

    Returns:
        {platform: [{account_alias, account_uid, games: [{account, game, status, reward, reason}]}]}
    """
    platforms: dict[str, dict[str, dict[str, object]]] = {}

    for item in results:
        if item.get("_notification_only") or _is_taygedo_community_detail_result(item):
            continue
        platform = item.get("platform", "未知")
        account = str(item.get("account", "未知"))
        account_uid = str(item.get("account_uid", ""))
        # 别名 = account 中 '/' 前的部分
        alias = account.split("/")[0] if "/" in account else account
        group_key = account_uid or f"alias:{alias}"

        if platform not in platforms:
            platforms[platform] = {}

        if group_key not in platforms[platform]:
            platforms[platform][group_key] = {
                "account_alias": alias,
                "account_uid": account_uid,
                "games": [],
            }

        platforms[platform][group_key]["games"].append(
            {
                "account": account,
                "game": item.get("game", "未知"),
                "status": item.get("status", "失败"),
                "reward": item.get("reward", ""),
                "reason": item.get("reason", ""),
                "details": item.get("details", []),
            }
        )

    # 转为列表格式
    result: dict[str, list[dict[str, object]]] = {}
    for platform, accounts in platforms.items():
        result[platform] = list(accounts.values())

    return result
