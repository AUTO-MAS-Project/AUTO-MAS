"""旧统一星铁托管升级时直接丢弃：归档原件、移除托管与队列引用。"""

from uuid import uuid4

import pytest

from app.core.config.upgrade import (
    convert_legacy,
    required_adapter_plugins,
    retire_legacy_hsr_configs,
)
from app.utils import io


def _collection(kind, entries):
    return {"order": [{"uid": uid, "type": kind} for uid in entries], "data": entries}


def test_retire_removes_hsr_script_accounts_and_queue_items(tmp_path):
    hsr_uid, maa_uid = str(uuid4()), str(uuid4())
    user_uid = str(uuid4())
    qid, hsr_item, maa_item = str(uuid4()), str(uuid4()), str(uuid4())
    hsr_script = {
        "Info": {"Name": "星铁", "M7APath": "M7A", "SRAPath": "SRA"},
        "UserData": _collection(
            "HSRUserConfig",
            {
                user_uid: {
                    "Info": {"Name": "甲", "Status": True, "Password": "secret"},
                    "Notify": {"Enabled": True},
                }
            },
        ),
    }
    scripts = {
        "order": [
            {"uid": hsr_uid, "type": "HSRConfig"},
            {"uid": maa_uid, "type": "MaaConfig"},
        ],
        "data": {hsr_uid: hsr_script, maa_uid: {"Info": {"Name": "方舟"}}},
    }
    queues = _collection(
        "QueueConfig",
        {
            qid: {
                "QueueItem": _collection(
                    "QueueItem",
                    {
                        hsr_item: {"Info": {"ScriptId": hsr_uid}},
                        maa_item: {"Info": {"ScriptId": maa_uid}},
                    },
                )
            }
        },
    )
    scripts_path = tmp_path / "scripts.yaml"
    queues_path = tmp_path / "queues.yaml"
    io.write_file(scripts_path, scripts)
    io.write_file(queues_path, queues)
    original_scripts, original_queues = (
        scripts_path.read_bytes(),
        queues_path.read_bytes(),
    )

    assert retire_legacy_hsr_configs(
        tmp_path, backup_dir=tmp_path / "backup/migrations"
    ) == ["星铁"]

    result = io.read_dict_file(scripts_path)
    assert result["order"] == [{"uid": maa_uid, "type": "MaaConfig"}]
    assert list(result["data"]) == [maa_uid]
    assert b"secret" not in scripts_path.read_bytes()
    queue = io.read_dict_file(queues_path)["data"][qid]["QueueItem"]
    assert [item["uid"] for item in queue["order"]] == [maa_item]
    assert list(queue["data"]) == [maa_item]

    archive = list(
        (tmp_path / "backup/migrations/retired-hsr-configs").glob("*/scripts.yaml")
    )
    assert len(archive) == 1 and archive[0].read_bytes() == original_scripts
    archive_queues = list(
        (tmp_path / "backup/migrations/retired-hsr-configs").glob("*/queues.yaml")
    )
    assert len(archive_queues) == 1
    assert archive_queues[0].read_bytes() == original_queues

    # 重复调用幂等，不再改写文件或生成新备份。
    before_scripts, before_queues = scripts_path.read_bytes(), queues_path.read_bytes()
    assert (
        retire_legacy_hsr_configs(tmp_path, backup_dir=tmp_path / "backup/migrations")
        == []
    )
    assert (scripts_path.read_bytes(), queues_path.read_bytes()) == (
        before_scripts,
        before_queues,
    )
    assert (
        len(
            list(
                (tmp_path / "backup/migrations/retired-hsr-configs").glob(
                    "*/scripts.yaml"
                )
            )
        )
        == 1
    )


def test_retire_cleans_desktop_session_targets(tmp_path):
    hsr_uid, other = str(uuid4()), str(uuid4())
    io.write_file(
        tmp_path / "scripts.yaml",
        _collection("HSRConfig", {hsr_uid: {"Info": {"Name": "星铁"}}}),
    )
    setting = tmp_path / "setting.yaml"
    io.write_file(
        setting,
        {"DesktopSession": {"StartOnOpen": [hsr_uid, other], "Targets": [hsr_uid]}},
    )

    assert retire_legacy_hsr_configs(
        tmp_path, backup_dir=tmp_path / "backup/migrations"
    ) == ["星铁"]

    desktop = io.read_dict_file(setting)["DesktopSession"]
    assert desktop["StartOnOpen"] == [other]
    assert desktop["Targets"] == []


def test_retire_keeps_active_files_when_backup_fails(tmp_path, monkeypatch):
    hsr_uid = str(uuid4())
    scripts = _collection("HSRConfig", {hsr_uid: {"Info": {"Name": "星铁"}}})
    path = tmp_path / "scripts.yaml"
    io.write_file(path, scripts)
    original = path.read_bytes()

    def fail(*args, **kwargs):
        raise PermissionError("archive is read-only")

    monkeypatch.setattr(io, "atomic_write", fail)
    with pytest.raises(PermissionError):
        retire_legacy_hsr_configs(tmp_path, backup_dir=tmp_path / "backup/migrations")
    assert path.read_bytes() == original


def test_retire_without_hsr_does_not_touch_files(tmp_path):
    path = tmp_path / "scripts.yaml"
    io.write_file(
        path,
        _collection("MaaConfig", {str(uuid4()): {"Info": {"Name": "方舟"}}}),
    )
    before = path.read_bytes()
    assert (
        retire_legacy_hsr_configs(tmp_path, backup_dir=tmp_path / "backup/migrations")
        == []
    )
    assert path.read_bytes() == before
    assert not (tmp_path / "backup/migrations/retired-hsr-configs").exists()


def test_legacy_json_drops_hsr_and_retire_cleans_its_queue(tmp_path):
    from app.config import ConfigCollection

    hsr_uid, maa_uid = str(uuid4()), str(uuid4())
    qid, hsr_item, maa_item = str(uuid4()), str(uuid4()), str(uuid4())

    def old(k, kind, entry):
        return {"instances": [{"uid": k, "type": kind}], k: entry}

    scripts = {
        "instances": [
            {"uid": hsr_uid, "type": "HSRConfig"},
            {"uid": maa_uid, "type": "SampleConfig"},
        ],
        hsr_uid: {"Info": {"Name": "星铁"}},
        maa_uid: {"Info": {"Name": "通用", "RootPath": "D:/repo"}},
    }
    io.write_file(tmp_path / "ScriptConfig.json", scripts)
    io.write_file(
        tmp_path / "QueueConfig.json",
        old(
            qid,
            "QueueConfig",
            {
                "SubConfigsInfo": {
                    "QueueItem": old(
                        hsr_item,
                        "QueueItem",
                        {"Info": {"ScriptId": hsr_uid}},
                    )
                }
            },
        ),
    )
    assert required_adapter_plugins(tmp_path) == {}

    from tests.support.script_adapter import SampleConfig

    collection = ConfigCollection.build([SampleConfig])
    converted = convert_legacy(scripts, collection, script_collection=True)
    assert converted["order"] == [{"uid": maa_uid, "type": "SampleConfig"}]
    assert list(converted["data"]) == [maa_uid]
    assert converted["data"][maa_uid]["info"]["name"] == "通用"

    # JSON 原件保留在归档目录，退役时据此清理队列引用。
    archive = tmp_path / "legacy-json"
    archive.mkdir(parents=True, exist_ok=True)
    io.atomic_write(
        archive / "ScriptConfig.json", (tmp_path / "ScriptConfig.json").read_bytes()
    )
    io.write_file(tmp_path / "scripts.yaml", converted)
    io.write_file(
        tmp_path / "queues.yaml",
        _collection(
            "QueueConfig",
            {
                qid: {
                    "QueueItem": _collection(
                        "QueueItem",
                        {
                            hsr_item: {"Info": {"ScriptId": hsr_uid}},
                            maa_item: {"Info": {"ScriptId": maa_uid}},
                        },
                    )
                }
            },
        ),
    )
    assert retire_legacy_hsr_configs(
        tmp_path, backup_dir=tmp_path / "backup/migrations"
    ) == ["星铁"]
    queue = io.read_dict_file(tmp_path / "queues.yaml")["data"][qid]["QueueItem"]
    assert [item["uid"] for item in queue["order"]] == [maa_item]
    assert list(queue["data"]) == [maa_item]


def test_retire_keeps_migrated_script_with_legacy_uid(tmp_path):
    """旧 UID 已被 SRA/M7A 新版托管沿用且改过时，历史快照不能把它删掉。"""
    uid = str(uuid4())
    qid, item = str(uuid4()), str(uuid4())
    io.write_file(
        tmp_path / "scripts.yaml",
        {
            "order": [{"uid": uid, "type": "M7AConfig"}],
            "data": {
                uid: {
                    "info": {"name": "迁移后的三月七"},
                    "users": {"order": [], "data": {}},
                }
            },
        },
    )
    io.write_file(
        tmp_path / "queues.yaml",
        _collection(
            "QueueConfig",
            {
                qid: {
                    "QueueItem": _collection(
                        "QueueItem", {item: {"Info": {"ScriptId": uid}}}
                    )
                }
            },
        ),
    )
    archive = tmp_path / "legacy-json"
    archive.mkdir()
    io.write_file(
        archive / "ScriptConfig.json",
        {
            "instances": [{"uid": uid, "type": "HSRConfig"}],
            uid: {"Info": {"Name": "旧星铁"}},
        },
    )
    scripts_before = (tmp_path / "scripts.yaml").read_bytes()
    queues_before = (tmp_path / "queues.yaml").read_bytes()

    assert (
        retire_legacy_hsr_configs(tmp_path, backup_dir=tmp_path / "backup/migrations")
        == []
    )
    assert (tmp_path / "scripts.yaml").read_bytes() == scripts_before
    assert (tmp_path / "queues.yaml").read_bytes() == queues_before


def test_retire_resumes_after_interrupted_reference_cleanup(tmp_path):
    """先清引用后删托管：中途退出后重启仍能继续清理剩余引用。"""
    hsr_uid = str(uuid4())
    qid, item = str(uuid4()), str(uuid4())
    io.write_file(
        tmp_path / "scripts.yaml",
        {
            "order": [{"uid": hsr_uid, "type": "HSRConfig"}],
            "data": {hsr_uid: {"Info": {"Name": "星铁"}}},
        },
    )
    io.write_file(
        tmp_path / "queues.yaml",
        _collection(
            "QueueConfig",
            {
                qid: {
                    "QueueItem": _collection(
                        "QueueItem", {item: {"Info": {"ScriptId": hsr_uid}}}
                    )
                }
            },
        ),
    )
    io.write_file(
        tmp_path / "setting.yaml",
        {"DesktopSession": {"StartOnOpen": [hsr_uid], "Targets": []}},
    )

    # 让 scripts.yaml 最后写入：在它之前中断时，队列与桌面引用已清理、托管还在。
    write = io.write_file

    def interrupt(path, payload):
        if path.name == "scripts.yaml":
            raise OSError("中断")
        write(path, payload)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(io, "write_file", interrupt)
        with pytest.raises(OSError, match="中断"):
            retire_legacy_hsr_configs(
                tmp_path, backup_dir=tmp_path / "backup/migrations"
            )

    assert io.read_dict_file(tmp_path / "queues.yaml")["data"][qid]["QueueItem"] == {
        "order": [],
        "data": {},
    }
    assert (
        io.read_dict_file(tmp_path / "setting.yaml")["DesktopSession"]["StartOnOpen"]
        == []
    )
    assert "HSRConfig" in (tmp_path / "scripts.yaml").read_text(encoding="utf-8")

    # 重启后继续完成：仍能找到旧托管并移除，不依赖完成标记。
    assert retire_legacy_hsr_configs(
        tmp_path, backup_dir=tmp_path / "backup/migrations"
    ) == ["星铁"]
    assert io.read_dict_file(tmp_path / "scripts.yaml")["order"] == []
    assert (
        retire_legacy_hsr_configs(tmp_path, backup_dir=tmp_path / "backup/migrations")
        == []
    )
