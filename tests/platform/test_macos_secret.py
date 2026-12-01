import base64
import sys
from typing import Annotated

import pytest
from pydantic import BaseModel
from pydantic_core import PydanticSerializationError

from app.config.fields.encrypted import encrypted
from app.config.fields.hints import UI_MASKED_VALUE
from app.utils.common.secret_format import MACOS_SECRET_PREFIX, ForeignSecretError
from app.utils.macos import secret

requires_macos = pytest.mark.skipif(sys.platform != "darwin", reason="macOS Keychain")


class Credential(BaseModel):
    token: Annotated[str, encrypted()]


@requires_macos
def test_persistence_export_restore_and_foreign_credential(tmp_path, monkeypatch):
    model = Credential(token="测试密钥🔑")
    snapshot = model.model_dump(context={"audience": "persist"})
    assert snapshot["token"].startswith(MACOS_SECRET_PREFIX)
    assert "测试密钥" not in snapshot["token"]
    assert Credential(token="测试密钥🔑").model_dump() != snapshot
    monkeypatch.chdir(tmp_path)
    assert Credential(**snapshot).model_dump(context={"audience": "export"}) == {
        "token": "测试密钥🔑"
    }
    exported = model.model_dump(context={"audience": "export"})
    assert Credential(**exported).model_dump() != snapshot

    windows = base64.b64encode(
        bytes.fromhex("01000000d08c9ddf0115d1118c7a00c04fc297eb")
    ).decode()
    assert Credential(token=windows).model_dump()["token"] == "DPAPI:" + windows
    with pytest.raises(ForeignSecretError, match="来自 Windows"):
        secret.dpapi_decrypt(windows)
    with pytest.raises(PydanticSerializationError, match="来自 Windows"):
        Credential(token=windows).model_dump(context={"audience": "export"})

    def denied(*args, **kwargs):
        raise secret.KeychainError("denied")

    monkeypatch.setattr(secret, "_profile_key", denied)
    locked = Credential(**snapshot)
    assert locked.model_dump(context={"audience": "persist"}) == snapshot
    assert locked.model_dump(context={"audience": "api"})["token"] == UI_MASKED_VALUE
    with pytest.raises(PydanticSerializationError, match="无法解密"):
        locked.model_dump(context={"audience": "export"})


@requires_macos
def test_authenticated_ciphertext_rejects_wrong_entropy_and_tampering():
    value = secret.dpapi_encrypt("secret", entropy=b"scope")
    assert secret.dpapi_decrypt(value, entropy=b"scope") == "secret"
    with pytest.raises(ValueError):
        secret.dpapi_decrypt(value, entropy=b"other")
    prefix, body = value.rsplit(":", 1)
    data = bytearray(base64.b64decode(body))
    data[-1] ^= 1
    with pytest.raises(ValueError):
        secret.dpapi_decrypt(
            prefix + ":" + base64.b64encode(data).decode(), entropy=b"scope"
        )


@pytest.mark.asyncio
@requires_macos
@pytest.mark.parametrize("source", ["locked", "windows"])
async def test_qq_status_preserves_unavailable_credentials(
    source, tmp_path, monkeypatch
):
    from app.api.openclaw_qq import get_status
    from app.core import Config
    from app.core.notify.bootstrap import RuntimeConfigView
    from app.models.config import GlobalConfig
    from tests.config_support import activate_config

    cipher = (
        secret.dpapi_encrypt("original")
        if source == "locked"
        else "DPAPI:"
        + base64.b64encode(
            bytes.fromhex("01000000d08c9ddf0115d1118c7a00c04fc297eb")
        ).decode()
    )
    config = GlobalConfig.build(
        payload={
            "Notify": {
                "OpenClawQQAppId": "test-bot",
                "OpenClawQQClientSecret": cipher,
                "OpenClawQQTargetOpenId": "owner",
            }
        }
    )
    await activate_config(config, tmp_path / "settings.yaml")
    monkeypatch.setattr(Config, "setting", config)

    def denied(*args, **kwargs):
        raise secret.KeychainError("denied")

    with monkeypatch.context() as locked:
        locked.setattr(secret, "_profile_key", denied)
        status = await get_status()
        assert status.code == 200 and status.state == "disconnected"
        assert (
            config.model_dump(context={"audience": "persist"})["Notify"][
                "OpenClawQQClientSecret"
            ]
            == cipher
        )
    if source == "windows":
        await RuntimeConfigView().update({"OpenClawQQClientSecret": "replacement"})
    assert (await get_status()).connected


@requires_macos
@pytest.mark.asyncio
async def test_qq_rebinding_with_locked_keychain_preserves_binding_and_can_retry(
    tmp_path, monkeypatch
):
    from unittest.mock import AsyncMock

    from app.config import config_manager
    from app.core import Config, Notify
    from app.core.notify.bootstrap import RuntimeConfigView
    from app.core.notify.channels.openclaw_qq.transport import Sender
    from app.models.config import GlobalConfig
    from tests.config_support import activate_config

    settings = tmp_path / "settings.yaml"
    config = GlobalConfig.build(payload={})
    await activate_config(config, settings)
    monkeypatch.setattr(Config, "setting", config)
    await RuntimeConfigView().update(
        {
            "OpenClawQQAppId": "old-bot",
            "OpenClawQQClientSecret": "old-secret",
            "OpenClawQQTargetOpenId": "old-user",
        }
    )
    await config_manager.flush()
    original = settings.read_bytes()
    sender = Sender(Notify.channel_sender("openclaw_qq").dependencies)
    monkeypatch.setattr(
        sender, "_request_json", AsyncMock(return_value={"access_token": "test-token"})
    )
    monkeypatch.setattr(sender, "_start_gateway", AsyncMock())
    binding_id = sender.credential_details()[0]
    replacement = dict(
        binding_id=binding_id,
        app_id="new-bot",
        client_secret="new-secret",
        user_openid="new-user",
    )

    def locked(*args, **kwargs):
        raise secret.KeychainError("钥匙串锁定")

    with monkeypatch.context() as patch:
        patch.setattr(secret, "_profile_key", locked)
        with pytest.raises(secret.KeychainError):
            await sender.set_credentials(**replacement)
    await config_manager.flush()
    assert settings.read_bytes() == original
    assert sender.credential_details() == (binding_id, "old-bot", "old-user", True)
    await sender.set_credentials(**replacement)
    await config_manager.flush()
    assert settings.read_bytes() != original
    assert config.Notify.OpenClawQQAppId == "new-bot"
    assert config.Notify.OpenClawQQClientSecret == "new-secret"
    assert config.Notify.OpenClawQQTargetOpenId == "new-user"


@pytest.mark.asyncio
@pytest.mark.parametrize("platform", ["win32", "linux"])
async def test_foreign_mac_secret_preserves_status_and_surfaces_corruption(
    platform, tmp_path, monkeypatch
):
    from importlib import import_module
    from types import SimpleNamespace

    from app.api.openclaw_qq import get_status
    from app.core import Config
    from app.models.config import GlobalConfig
    from tests.config_support import activate_config

    fields = import_module("app.config.fields.encrypted")
    monkeypatch.setattr(fields, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setattr(
        fields, "dpapi_decrypt", lambda value: pytest.fail("外来密文不应调用本机解密器")
    )
    cipher = MACOS_SECRET_PREFIX + "0" * 64 + ":" + base64.b64encode(b"x" * 29).decode()
    config = GlobalConfig.build(payload={"Notify": {"OpenClawQQClientSecret": cipher}})
    await activate_config(config, tmp_path / "settings.yaml")
    monkeypatch.setattr(Config, "setting", config)
    status = await get_status()
    assert status.code == 200 and status.state == "disconnected"
    assert (
        config.model_dump(context={"audience": "persist"})["Notify"][
            "OpenClawQQClientSecret"
        ]
        == cipher
    )
    assert (
        Credential(token=cipher).model_dump(context={"audience": "api"})["token"]
        == UI_MASKED_VALUE
    )
    with pytest.raises(PydanticSerializationError):
        config.model_dump(context={"audience": "export"})
    malformed = Credential(token=MACOS_SECRET_PREFIX + "damaged")
    damaged = GlobalConfig.build(
        payload={"Notify": {"OpenClawQQClientSecret": MACOS_SECRET_PREFIX + "damaged"}}
    )
    await activate_config(damaged, tmp_path / "damaged.yaml")
    monkeypatch.setattr(Config, "setting", damaged)
    assert (await get_status()).code == 500
    with pytest.raises(PydanticSerializationError):
        malformed.model_dump(context={"audience": "export"})


@requires_macos
@pytest.mark.asyncio
async def test_community_account_replaces_foreign_credential_without_losing_results(
    tmp_path, monkeypatch, isolated_app_paths
):
    from datetime import datetime

    from app.api.community.accounts import (
        GameSignAccountUpdateIn,
        update_game_sign_account,
    )
    from app.core import Config
    from app.models.config import ToolsConfig
    from app.tools.common.community.providers import cloud_genshin, skland
    from app.utils import UTC8
    from tests.config_support import activate_config

    tools = ToolsConfig.build(payload={})
    await activate_config(tools, tmp_path / "tools.yaml")
    await activate_config(tools.GameSign_Accounts, tmp_path / "accounts.yaml")
    monkeypatch.setattr(Config, "ToolsConfig", tools)
    monkeypatch.setattr(
        Config, "_game_sign_result_date", datetime.now(UTC8).strftime("%Y-%m-%d")
    )
    uid, account = await Config.add_game_sign_account()
    account_id = str(uid)
    token = (
        "DPAPI:"
        + base64.b64encode(
            bytes.fromhex("01000000d08c9ddf0115d1118c7a00c04fc297eb")
        ).decode()
    )
    signed_at = datetime(2026, 1, 2, tzinfo=UTC8)
    await account.update(
        type(account).model_validate(
            {"GameSignAccount": {"TaygedoToken": token, "LastSignDate": signed_at}}
        ),
        check_visibility=False,
    )
    tools._game_sign_result_data["Taygedo"] = [{"account_uid": account_id}]

    async def edit(**data):
        request = GameSignAccountUpdateIn.model_validate(
            {"accountId": account_id, "data": data}
        )
        assert (await update_game_sign_account(request)).code == 200

    with monkeypatch.context() as patch:

        def unexpected_validation(*args):
            pytest.fail("保留旧凭据时不应触发上游凭据校验")

        patch.setattr(skland, "validate_skland_credential", unexpected_validation)
        patch.setattr(
            cloud_genshin, "validate_cloud_genshin_token", unexpected_validation
        )
        await edit(
            Name="renamed",
            TaygedoToken=UI_MASKED_VALUE,
            SklandToken=UI_MASKED_VALUE,
            CloudGenshinToken=UI_MASKED_VALUE,
        )
    assert account.GameSignAccount.Name == "renamed"
    assert (
        account.model_dump(context={"audience": "persist"})["GameSignAccount"][
            "TaygedoToken"
        ]
        == token
    )
    assert account.GameSignAccount.LastSignDate == signed_at
    assert tools._game_sign_result_data["Taygedo"]

    await edit(TaygedoToken="fresh-token")
    assert account.GameSignAccount.TaygedoToken == "fresh-token"
    assert account.GameSignAccount.LastSignDate == datetime(2000, 1, 1, tzinfo=UTC8)
    assert "Taygedo" not in tools._game_sign_result_data


@pytest.mark.asyncio
@pytest.mark.parametrize("entrypoint", ["manual", "scheduled"])
async def test_community_sign_isolates_unreadable_credentials(
    entrypoint, tmp_path, monkeypatch, isolated_app_paths
):
    from datetime import datetime, timedelta
    from importlib import import_module
    from unittest.mock import AsyncMock

    from app.api.community.accounts import manual_game_sign
    from app.core import Config, Notify
    from app.core.timer import MainTimer
    from app.models.config import ToolsConfig
    from app.tools.common.community import sign
    from app.tools.common.community.providers import skland
    from app.utils import UTC8
    from tests.config_support import activate_config

    if sys.platform != "darwin":
        fields = import_module("app.config.fields.encrypted")
        monkeypatch.setattr(fields, "dpapi_encrypt", lambda value: value.encode().hex())
        monkeypatch.setattr(
            fields, "dpapi_decrypt", lambda value: bytes.fromhex(value).decode()
        )

    tools = ToolsConfig.build(payload={"GameSign": {"Enabled": True}})
    await activate_config(tools, tmp_path / "tools.yaml")
    await activate_config(tools.GameSign_Accounts, tmp_path / "accounts.yaml")
    monkeypatch.setattr(Config, "ToolsConfig", tools)
    monkeypatch.setattr(Config, "_game_sign_result_date", "")

    async def add(**credentials):
        uid, account = await Config.add_game_sign_account()
        await account.update(
            type(account).model_validate({"GameSignAccount": credentials}),
            check_visibility=False,
        )
        return str(uid), account.GameSignAccount

    foreign = (
        MACOS_SECRET_PREFIX + "0" * 64 + ":" + base64.b64encode(b"x" * 29).decode()
    )
    first, first_group = await add(TaygedoToken=foreign)
    mixed, mixed_group = await add(
        TaygedoToken=MACOS_SECRET_PREFIX + "damaged", SklandToken="test-mixed"
    )
    healthy, healthy_group = await add(SklandToken="test-healthy")
    upstream = AsyncMock(return_value={"arknights": {"成功": ["角色"]}})
    monkeypatch.setattr(skland, "skland_sign_in", upstream)
    monkeypatch.setattr(sign, "check_community_system_time", AsyncMock())
    monkeypatch.setattr(Notify.community, "submit", AsyncMock(return_value=[]))

    if entrypoint == "manual":
        response = await manual_game_sign()
        assert response.code == 200 and response.status == "warning"
    else:
        results = await MainTimer.try_community_for_task(source="task_scheduled")
        assert len(results) == 4

    assert [call.args[0] for call in upstream.await_args_list] == [
        "test-mixed",
        "test-healthy",
    ]
    results = tools._game_sign_result_data
    assert {group["account_uid"] for group in results["森空岛"]} == {mixed, healthy}
    assert all(group["games"][0]["status"] == "成功" for group in results["森空岛"])
    assert {group["account_uid"] for group in results["塔吉多"]} == {first, mixed}
    assert all(
        group["games"][0]["status"] == "失败"
        and "无法读取" in group["games"][0]["reason"]
        for group in results["塔吉多"]
    )
    assert (
        first_group.LastSignDate.year
        == mixed_group.LastSignDate.year
        == tools.GameSign.LastSignDate.year
        == 2000
    )
    assert healthy_group.LastSignDate.date() == datetime.now(UTC8).date()

    if entrypoint == "scheduled":
        from app.config import config_manager
        from app.config.fields.encrypted import EncryptedValue
        from app.tools.common.community.providers import taygedo

        # 重新从当日快照读取，重复触发连时间校准与失败通知也跳过。
        await config_manager.flush()
        tools = ToolsConfig.build()
        await activate_config(tools, tmp_path / "tools.yaml")
        await activate_config(tools.GameSign_Accounts, tmp_path / "accounts.yaml")
        monkeypatch.setattr(Config, "ToolsConfig", tools)
        Config._restore_game_sign_results()
        notify = AsyncMock(return_value=[])
        monkeypatch.setattr(Notify.community, "send", notify)
        assert await MainTimer._execute_community_sign(source="scheduled") == []
        notify.assert_not_awaited()
        assert upstream.await_count == 2
        assert sign.check_community_system_time.await_count == 1

        repaired = AsyncMock(
            return_value=(
                [{"platform": "塔吉多", "game": "幻塔", "status": "成功"}],
                taygedo.parse_taygedo_credential("fresh-token"),
            )
        )
        monkeypatch.setattr(taygedo, "sign_taygedo", repaired)
        await Config.update_game_sign_account(
            mixed, {"GameSignAccount": {"TaygedoToken": "fresh-token"}}
        )
        # 换绑后立即重启，恢复路径也必须看到已清除的尝试记录。
        Config._restore_game_sign_results()
        assert "TaygedoToken" not in tools._game_sign_attempts[mixed]
        assert tools._game_sign_attempts[mixed]["SklandToken"] is True
        retried = await MainTimer.try_community_for_task(source="task_scheduled")
        assert [(row["account_uid"], row["game"]) for row in retried] == [
            (mixed, "幻塔")
        ]
        repaired.assert_awaited_once()
        assert upstream.await_count == 2
        assert {
            group["account_uid"] for group in tools._game_sign_result_data["森空岛"]
        } == {mixed, healthy}

        # 钥匙串解锁也可恢复，用户无需编辑账号。
        decrypt = EncryptedValue._decrypt
        monkeypatch.setattr(
            EncryptedValue,
            "_decrypt",
            lambda value: (
                "fresh-token" if value.ciphertext() == foreign else decrypt(value)
            ),
        )
        unlocked = await MainTimer.try_community_for_task(source="task_scheduled")
        assert [(row["account_uid"], row["game"]) for row in unlocked] == [
            (first, "幻塔")
        ]
        assert repaired.await_count == 2
        assert upstream.await_count == 2
        assert await MainTimer.try_community_for_task(source="task_scheduled") == []

        # 手动执行仍重新检查全部已配置平台。
        await manual_game_sign()
        assert repaired.await_count == 4
        assert upstream.await_count == 4

        # UTC+8 换日后重新尝试全部启用的平台。
        class Tomorrow(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime.now(tz) + timedelta(days=1)

        for module in (
            "app.core.community.sign",
            "app.core.timer",
            "app.core.config.manager",
        ):
            monkeypatch.setattr(import_module(module), "datetime", Tomorrow)
        following_day = await MainTimer.try_community_for_task(source="task_scheduled")
        assert len(following_day) == 4
        assert repaired.await_count == 6
        assert upstream.await_count == 6
        assert await MainTimer.try_community_for_task(source="task_scheduled") == []
