import ntpath
import os
from pathlib import Path
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
import yaml

from app.config import config_manager
from app.models.config import GeneralConfig
from app.task.general import share_service
from tests.config_support import activate_config


@pytest.mark.asyncio
async def test_log_template_uses_recipient_local_appdata(tmp_path, monkeypatch):
    root = tmp_path / "install"
    roaming = tmp_path / "roaming"
    local = tmp_path / "redirected" / "sender"
    relative = Path("logs") / "2000-01-01.log"
    for directory in (root, roaming, local / relative.parent):
        directory.mkdir(parents=True)
    (local / relative).touch()
    (root / "run.exe").touch()
    monkeypatch.setattr(share_service, "IS_WINDOWS", True)
    # 旧字符串字段保持用户选择的别名拼写；原生配置路径已由模型解析。
    if os.name == "nt":
        # 无需开发者模式或创建符号链接的特权。
        roaming_alias = roaming / ".." / roaming.name
    else:
        roaming_alias = tmp_path / "roaming-alias"
        roaming_alias.symlink_to(roaming, target_is_directory=True)
    monkeypatch.setenv("APPDATA", str(roaming_alias))
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    script = GeneralConfig(
        Info={"RootPath": root},
        Script={
            "ScriptPath": root / "run.exe",
            "ConfigPath": root / "settings.json",
            "TrackProcessExe": str(roaming_alias / "tracked.exe"),
            "LogPath": local / relative,
            "LogPathFormat": "%Y-%m-%d",
        },
    )
    store, center = Mock(), AsyncMock()
    store.get_script.return_value = script
    store.update_script = AsyncMock()
    service = share_service.GeneralShareService(scripts=store, config_center=center)
    uid = str(uuid4())
    exported, risks = service.build_share_config(uid, "template")
    assert exported["Script"]["LogPath"] == f"%LOCALAPPDATA%/{relative}"
    assert exported["Script"]["TrackProcessExe"] == "%APPDATA%/tracked.exe"
    assert exported["Script"]["ConfigPath"] == str(
        Path("C:/脚本根目录") / "settings.json"
    )
    assert exported["Script"]["ScriptPath"] == str(Path("C:/脚本根目录") / "run.exe")
    assert script.Script.LogPath == local / relative
    assert not [risk for risk in risks if risk["field"] == "Script.LogPath"]

    # Linux 上注入 Python 自带的 Windows 环境变量展开，Windows 直接走原生实现。
    receiver = tmp_path / "recipient" / "cache"
    monkeypatch.setenv("LOCALAPPDATA", str(receiver))
    if os.name != "nt":
        monkeypatch.setattr(os.path, "expandvars", ntpath.expandvars)
    center.download_template.return_value = exported
    await service.import_script_from_share(uid, "template", None)
    imported = store.update_script.await_args.args[1]
    assert imported.Script.LogPath == receiver / relative
    assert imported.Script.LogPathFormat == "%Y-%m-%d"
    persisted = tmp_path / "receiver.yaml"
    await activate_config(imported, persisted)
    await imported.commit()
    await config_manager.flush()
    reloaded = GeneralConfig.model_validate(
        yaml.safe_load(persisted.read_text("utf-8"))
    )
    assert reloaded.Script.LogPath == receiver / relative
