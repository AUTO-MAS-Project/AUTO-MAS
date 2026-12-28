"""Core SDK 的版本声明、发行约束和历史分配回执。"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

from packaging.version import Version
from version_tags import git

CORE_PROJECT = Path("plugins/auto_mas_core/pyproject.toml")
LEGACY_VERSION = Path("plugins/auto_mas_core/src/auto_mas_core/_version.py")
_NUMBER = r"(?:0|[1-9][0-9]*)"
VERSION_PATTERN = re.compile(
    rf"^(?P<prefix>{_NUMBER}\.{_NUMBER}\.{_NUMBER}(?:a{_NUMBER}|b{_NUMBER}|rc{_NUMBER})?)(?:\.dev(?P<dev>{_NUMBER}))?$"
)


@dataclass(frozen=True)
class SdkVersion:
    prefix: str
    dev: int | None

    @property
    def value(self) -> str:
        return f"{self.prefix}.dev{self.dev}" if self.dev is not None else self.prefix

    @property
    def order_key(self) -> Version:
        return Version(self.value)


def parse_version(raw: str) -> SdkVersion:
    match = VERSION_PATTERN.fullmatch(raw.strip())
    if match is None:
        raise ValueError(f"无效 Core SDK 版本：{raw!r}")
    dev = match.group("dev")
    return SdkVersion(match.group("prefix"), int(dev) if dev is not None else None)


def _legacy_version(text: str) -> str:
    match = re.search(r"(?m)^__version__\s*=\s*['\"]([^'\"]+)['\"]\s*$", text)
    if match is None:
        raise ValueError("旧 Core 缺少 __version__")
    return match.group(1)


def read_core_version(root: Path, *, ref: str | None = None) -> SdkVersion:
    text = (
        (root / CORE_PROJECT).read_text(encoding="utf-8-sig")
        if ref is None
        else git(root, "show", f"{ref}:{CORE_PROJECT.as_posix()}")
    )
    project = tomllib.loads(text)
    raw = project.get("project", {}).get("version")
    if isinstance(raw, str):
        return parse_version(raw)
    # 旧发行标签和分配回执仍指向迁移前的动态声明，工作区只接受静态版本。
    dynamic = project.get("tool", {}).get("setuptools", {}).get("dynamic", {})
    if (
        ref is not None
        and dynamic.get("version", {}).get("attr")
        == "auto_mas_core._version.__version__"
    ):
        legacy = git(root, "show", f"{ref}:{LEGACY_VERSION.as_posix()}")
        return parse_version(_legacy_version(legacy))
    raise ValueError(f"{CORE_PROJECT} 缺少静态 version 字段")


def render_core_version(text: str, value: str) -> str:
    """发版与开发修订共用写入规则，只替换 [project] 下的静态版本。"""
    parse_version(value)
    if not isinstance(tomllib.loads(text).get("project", {}).get("version"), str):
        raise ValueError("Core 缺少静态 version 字段")
    section = re.search(r"(?ms)^\[project\][^\S\n]*\n(?P<body>.*?)(?=^\[|\Z)", text)
    if section is None:
        raise ValueError("Core 缺少 [project] 段")
    body, count = re.subn(
        r"""(?m)^([ \t]*version\s*=\s*)["'][^"']*["']""",
        lambda match: f'{match.group(1)}"{value}"',
        section.group("body"),
        count=1,
    )
    if count != 1:
        raise ValueError("Core 缺少静态 version 字段")
    return text[: section.start("body")] + body + text[section.end("body") :]


def update_core_version(root: Path, value: str) -> None:
    project = root / CORE_PROJECT
    text = render_core_version(project.read_text(encoding="utf-8-sig"), value)
    project.write_text(text, encoding="utf-8", newline="\n")


def check_release_version(current: SdkVersion, target: SdkVersion) -> None:
    if target.dev is not None or target.order_key < current.order_key:
        raise ValueError(
            f"发行 SDK 不能回退或带 .devN：当前 {current.value}，目标 {target.value}"
        )


def check_release_sdk(app_version: str, actual: SdkVersion) -> None:
    expected = str(Version(app_version))
    if actual.value != expected:
        raise ValueError(
            f"发行 SDK {actual.value} 与主程序目标 {expected} 不一致，请重新运行「准备发版」"
        )


def development_receipts(
    root: Path, ref: str, *, limit: int | None = None
) -> list[tuple[str, SdkVersion]]:
    """只认第一父链的 SDK 机器人回执，普通 PR 中声明的版本不占号。"""
    commits = git(
        root,
        "log",
        "--first-parent",
        "--committer=auto-mas-sdk-bot\\[bot\\]@users.noreply.github.com",
        "--grep=^SDK-Version-Checkpoint:",
        "--format=%H",
        *([f"--max-count={limit}"] if limit else []),
        ref,
    )
    result = []
    for commit in commits.splitlines():
        subject, *body = git(root, "show", "-s", "--format=%B", commit).splitlines()
        if not subject.startswith("ci(sdk): assign "):
            raise ValueError(f"{commit} 的 SDK 回写标题无效")
        version = parse_version(subject.removeprefix("ci(sdk): assign "))
        if (
            version.dev is None
            or f"SDK-Version-Checkpoint: {version.value}" not in body
        ):
            raise ValueError(f"{commit} 的 SDK 回执与开发版本不符")
        result.append((commit, version))
    return result
