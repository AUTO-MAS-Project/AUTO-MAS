"""旧星铁托管拆分后的账号、调度和中断重试。"""

from uuid import uuid4

import pytest

from app.core.config.hsr_upgrade import has_migrated_hsr, migrate_hsr
from app.core.config.upgrade import backup_legacy_hsr, required_adapter_plugins
from app.utils import io


def _collection(kind, entries):
    return {"order": [{"uid": uid, "type": kind} for uid in entries], "data": entries}


@pytest.mark.parametrize(
    ("source", "settings", "expected"),
    [
        ("shared", {}, {"sra_adapter"}),
        (
            "independent",
            {"Managed": {"TaskMapping": '{"Daily":"M7A","ReceiveRewards":"M7A"}'}},
            {"m7a_adapter"},
        ),
        ("native", {"Control": {"SRA": True}}, {"sra_adapter"}),
        ("native", {}, {"sra_adapter", "m7a_adapter"}),
        (
            "independent",
            {"TaskSwitch": {"Daily": False, "ReceiveRewards": False}},
            {"sra_adapter", "m7a_adapter"},
        ),
    ],
)
def test_required_engines_match_account_plan(tmp_path, source, settings, expected):
    user = {"Info": {"Base": source}, **settings}
    script = {
        "Info": {"M7APath": "M7A", "SRAPath": "SRA"},
        "UserData": _collection("HSRUserConfig", {str(uuid4()): user}),
    }
    file = tmp_path / "scripts.yaml"
    io.write_file(file, _collection("HSRConfig", {str(uuid4()): script}))
    before = file.read_bytes()
    assert set(required_adapter_plugins(tmp_path)) == expected
    assert file.read_bytes() == before


def test_split_keeps_queue_filters_on_retry(tmp_path, monkeypatch):
    sid, a, b, qid, both, one, other = [str(uuid4()) for _ in range(7)]
    users = _collection(
        "HSRUserConfig",
        {
            a: {
                "Info": {"Name": "甲", "Status": True, "Password": "secret"},
                "Notify": {"Enabled": True},
            },
            b: {"Info": {"Name": "乙", "Base": "native"}, "Control": {"M7A": True}},
        },
    )
    hsr = {
        "Info": {"Name": "星铁", "SRAProfile": "profile"},
        "UserData": users,
        "TaskMapping": {"ReceiveRewards": "M7A"},
    }
    scripts = tmp_path / "scripts.yaml"
    queues = tmp_path / "queues.yaml"
    io.write_file(scripts, _collection("HSRConfig", {sid: hsr}))
    day = {"Days": ["Monday"]}
    items = _collection(
        "QueueItem",
        {
            both: {"Info": {"ScriptId": sid, "UserIds": [a]}, "Schedule": day},
            one: {"Info": {"ScriptId": sid, "UserIds": [b]}},
            other: {"Info": {"ScriptId": "-"}},
        },
    )
    io.write_file(queues, _collection("QueueConfig", {qid: {"QueueItem": items}}))
    backup_legacy_hsr(tmp_path, tmp_path / "data.db")
    old = scripts.read_bytes(), queues.read_bytes()
    with pytest.raises(ValueError, match="未就绪"):
        migrate_hsr(tmp_path, {"SRAConfig"})
    assert (scripts.read_bytes(), queues.read_bytes()) == old

    registered = {"SRAConfig", "M7AConfig"}
    write = io.write_file

    def interrupt(path, payload):
        if path == scripts:
            raise OSError("中断")
        write(path, payload)

    with monkeypatch.context() as patch:
        patch.setattr(io, "write_file", interrupt)
        with pytest.raises(OSError, match="中断"):
            migrate_hsr(tmp_path, registered)
    assert migrate_hsr(tmp_path, registered)
    assert not migrate_hsr(tmp_path, registered)
    assert has_migrated_hsr(tmp_path)
    archive = tmp_path / "legacy-hsr-plugin"
    assert (
        (archive / scripts.name).read_bytes(),
        (archive / queues.name).read_bytes(),
    ) == old
    assert b"secret" not in scripts.read_bytes()
    result = io.read_dict_file(scripts)
    sra, m7a = result["order"]
    assert sra == {"type": "SRAConfig", "uid": sid}
    assert m7a["type"] == "M7AConfig"
    mid = m7a["uid"]
    first = result["data"][sid]["users"]["data"][a]
    assert first["account"]["plan_name"] == "profile" and first["notify"]["enabled"]
    assert not first["info"]["enabled"]
    second = result["data"][mid]["users"]
    new_a = second["order"][0]["uid"]
    assert new_a != a
    assert all(
        not u["info"]["enabled"] and not u["info"]["task"]
        for u in second["data"].values()
    )
    queue = io.read_dict_file(queues)["data"][qid]["QueueItem"]
    ids = [item["uid"] for item in queue["order"]]
    assert len(ids) == len(set(ids)) == 4
    assert ids[0] == both and ids[2:] == [one, other]
    assert queue["data"][ids[1]] == {
        "Info": {"ScriptId": mid, "UserIds": [new_a]},
        "Schedule": day,
    }
    assert queue["data"][one]["Info"] == {"ScriptId": mid, "UserIds": [b]}
    assert queue["data"][other] == items["data"][other]


def test_json_nested_hsr_uses_same_split_and_keeps_webhooks(tmp_path):
    from app.core import Config
    from app.core.config.upgrade import convert_legacy

    sid, uid, hook = (str(uuid4()) for _ in range(3))

    def old(k, kind, entry):
        return {"instances": [{"uid": k, "type": kind}], k: entry}

    hooks = old(hook, "Webhook", {"Info": {"Name": "旧通知"}})
    users = old(
        uid,
        "HSRUserConfig",
        {
            "Info": {"Name": "甲", "Base": "native"},
            "Control": {"SRA": True},
            "SubConfigsInfo": {"Notify_CustomWebhooks": hooks},
        },
    )
    source = old(
        sid,
        "HSRConfig",
        {
            "Info": {"Name": "星铁", "SRAProfile": "方案"},
            "SubConfigsInfo": {"UserData": users},
        },
    )
    io.write_file(tmp_path / "ScriptConfig.json", source)
    assert set(required_adapter_plugins(tmp_path)) == {"sra_adapter"}
    document = convert_legacy(source, Config.ScriptConfig, script_collection=True)
    path = tmp_path / "scripts.yaml"
    io.write_file(path, document)
    assert migrate_hsr(tmp_path, {"SRAConfig"})
    result = io.read_dict_file(path)
    assert result["order"] == [{"uid": sid, "type": "SRAConfig"}]
    account = result["data"][sid]["users"]["data"][uid]
    assert not account["info"]["enabled"] and account["account"]["plan_name"] == "方案"
    assert account["custom_webhooks"]["data"][hook] == hooks[hook]
