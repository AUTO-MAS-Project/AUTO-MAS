"""macOS 钥匙串、配置落盘和迁移导出的回归测试。"""

import base64
import hashlib
import sys

import pytest
from pydantic_core import PydanticSerializationError

from app.config import config_manager
from app.models.config import GlobalConfig
from app.utils import io as config_io
from app.utils.common.secret_format import MACOS_SECRET_PREFIX
from app.utils.macos import secret
from tests.config_support import activate_config

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="macOS Keychain")


@pytest.mark.asyncio
async def test_keychain_config_export_and_import(tmp_path, monkeypatch):
    source = tmp_path / "source" / "setting.yaml"
    setting = await activate_config(GlobalConfig.build(), source)
    plaintext = "迁移测试凭据🔑"
    setting.Notify.AuthorizationCode = plaintext
    await setting.commit()
    await config_manager.flush()

    ciphertext = config_io.read_dict_file(source)["Notify"]["AuthorizationCode"]
    assert ciphertext.startswith(MACOS_SECRET_PREFIX)
    assert plaintext not in ciphertext
    reloaded = await activate_config(GlobalConfig.build(), source)
    assert reloaded.Notify.AuthorizationCode == plaintext

    target = tmp_path / "target"
    await config_manager.export(target)
    imported_file = target / source.name
    assert (
        config_io.read_dict_file(imported_file)["Notify"]["AuthorizationCode"]
        == plaintext
    )

    # 模拟新的数据目录启动：导入明文时应使用该目录的钥匙串密钥。
    account = hashlib.sha256(b"auto-mas test import profile").hexdigest()
    monkeypatch.setattr(secret, "_PROFILE_ACCOUNT", account)
    imported = await activate_config(GlobalConfig.build(), imported_file)
    restored = config_io.read_dict_file(imported_file)["Notify"]["AuthorizationCode"]
    assert restored.startswith(f"{MACOS_SECRET_PREFIX}{account}:")
    assert restored != ciphertext
    assert imported.Notify.AuthorizationCode == plaintext


@pytest.mark.asyncio
async def test_copied_windows_secret_stays_encrypted_on_mac(tmp_path):
    # 历史无标签 DPAPI 值以固定的 Windows 数据保护标识开头。
    raw = base64.b64encode(
        bytes.fromhex("01000000d08c9ddf0115d1118c7a00c04fc297eb")
    ).decode()
    path = tmp_path / "setting.yaml"
    config_io.write_file(path, {"Notify": {"AuthorizationCode": raw}})
    setting = await activate_config(GlobalConfig.build(), path)
    assert setting.Notify.AuthorizationCode == ""
    setting.Notify.SMTPServerAddress = "smtp.example.com"
    await setting.commit()
    await config_manager.flush()
    saved = config_io.read_dict_file(path)["Notify"]
    assert saved["SMTPServerAddress"] == "smtp.example.com"
    assert saved["AuthorizationCode"] == "DPAPI:" + raw
    with pytest.raises(PydanticSerializationError, match="来自 Windows"):
        await config_manager.export(tmp_path / "export")


def test_keychain_cipher_authenticates_data():
    value = secret.dpapi_encrypt("测试凭据", entropy=b"scope")
    assert secret.dpapi_decrypt(value, entropy=b"scope") == "测试凭据"
    prefix, encoded = value.rsplit(":", 1)
    payload = bytearray(base64.b64decode(encoded))
    payload[-1] ^= 1
    tampered = prefix + ":" + base64.b64encode(payload).decode()
    with pytest.raises(ValueError):
        secret.dpapi_decrypt(tampered, entropy=b"scope")
