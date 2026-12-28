"""活动日历在专项热更期间隔离缺失的声明和账号字段。"""

from types import SimpleNamespace

from app.core import Config, GameCalendar, Plugin


def test_calendar_refresh_uses_live_adapters_and_skips_invalid_accounts(monkeypatch):
    class BlueArchive:
        users = {}

    class Other:
        users = {"ok": SimpleNamespace(info=SimpleNamespace(enabled=True))}

    class Broken:
        @property
        def users(self):
            raise RuntimeError("插件已卸载")

    class BadAccount:
        @property
        def info(self):
            raise RuntimeError("账号已释放")

    def account(region, enabled=True):
        return SimpleNamespace(
            info=SimpleNamespace(enabled=enabled, activity_line_type=region)
        )

    BlueArchive.users.update(
        {
            "missing": SimpleNamespace(info=SimpleNamespace(enabled=True)),
            "invalid": account([]),
            "disabled": account("CN", False),
            "broken": BadAccount(),
            "jp": account("JP"),
            "global": account("Globle"),
        }
    )
    declarations = {
        "bad": SimpleNamespace(script_type=Broken, activity_game="genshin"),
        "other": SimpleNamespace(script_type=Other, activity_game="zenless"),
        "ba": SimpleNamespace(script_type=BlueArchive, activity_game="bluearchive"),
    }
    monkeypatch.setattr(
        Config, "ScriptConfig", {"ba": BlueArchive(), "bad": Broken(), "other": Other()}
    )
    monkeypatch.setattr(Plugin, "list_plugins", lambda: list(declarations))
    monkeypatch.setattr(
        Plugin,
        "registered_script",
        lambda key: (key, declarations[key]) if declarations[key] else None,
    )
    other = {("zenless", "zzz")}
    targets = GameCalendar._notification_games
    assert set(targets()) == other | {
        ("bluearchive", "ba-jp"),
        ("bluearchive", "ba-global"),
    }
    for unavailable in (
        None,
        SimpleNamespace(script_type=BlueArchive),
        SimpleNamespace(script_type=BlueArchive, activity_game="unknown"),
    ):
        declarations["ba"] = unavailable
        assert set(targets()) == other
    declarations["ba"] = SimpleNamespace(
        script_type=BlueArchive, activity_game="bluearchive"
    )
    BlueArchive.users = {"cn": account("CN")}
    assert set(targets()) == other | {("bluearchive", "ba-cn")}
