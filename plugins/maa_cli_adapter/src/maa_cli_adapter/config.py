"""托管保留 maa-cli 原生目录，上游解析每个账号选择的任务和连接配置。"""

import asyncio
import errno
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Annotated, Literal

from auto_mas_core import (
    Config,
    ConfigCollection,
    ConfigGroup,
    DeclarativeBlock,
    FilePath,
    FolderPath,
    ScriptEntry,
    Trigger,
    UserEntry,
    collection,
    select,
    trigger_field,
    ui,
)
from auto_mas_core.host.utils_common_process_runner import ProcessRunner
from pydantic import Field

_PRESET = Path(__file__).parent / "preset"
_EXTENSIONS = {".json", ".yaml", ".yml", ".toml"}


def config_name(value: str) -> str:
    name = value.strip()
    # maa-cli replaces the last extension, so daily.alt would actually select daily.
    if (
        not name
        or name in (".", "..")
        or "." in name[1:]
        or Path(name).name != name
        or name.startswith("-")
    ):
        raise ValueError("任务和连接配置应填写文件名，省略目录和扩展名。")
    return name


class MaaCliUserConfig(UserEntry):
    ui_blocks = (DeclarativeBlock(("info", "task")),)

    class Task(ConfigGroup):
        name: Annotated[
            str, select(option_source="tasks", depends_on={"configUid": "$uid"})
        ] = Field(default="award", description="任务")
        profile: Annotated[
            str, select(option_source="profiles", depends_on={"configUid": "$uid"})
        ] = Field(default="playcover", description="连接配置名（不含扩展名）")
        dry_run: bool = Field(default=False, description="仅校验配置")

    task: Task = Field(default_factory=Task, description="maa-cli 任务")


class MaaCliConfig(ScriptEntry):
    ui_blocks = (DeclarativeBlock(("info", "cli")),)

    class Cli(ConfigGroup):
        executable: FilePath = Field(
            default=None, description="maa 可执行文件（留空自动查找）"
        )
        directory: Annotated[FolderPath, ui(action_ref="cli.open_directory")] = Field(
            default=None,
            description="maa-cli 配置目录（留空使用此托管的 PlayCover 预设）",
        )
        open_directory: Trigger = Field(
            default=None, description="在访达中打开配置目录"
        )
        timeout_minutes: int = Field(
            default=120, ge=1, description="每个账号的最长运行时间（分钟）"
        )

    cli: Cli = Field(default_factory=Cli, description="maa-cli")
    users: ConfigCollection[MaaCliUserConfig] = collection(MaaCliUserConfig)

    def config_directory(self, *, editable: bool = False) -> Path:
        if self.cli.directory:
            return self.cli.directory
        private = Config.data_path / str(self.uid) / "maa-cli"
        if private.exists():
            return private
        if not editable:
            return _PRESET
        private.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=private.parent) as staging:
            seed = Path(staging) / "preset"
            for source in _PRESET.rglob("*"):
                if source.is_file():
                    target = seed / source.relative_to(_PRESET)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(source, target)
            try:
                seed.rename(private)
            except OSError as error:
                if (
                    error.errno not in (errno.EEXIST, errno.ENOTEMPTY)
                    or not private.is_dir()
                ):
                    raise
        return private

    def choices(self, group: Literal["tasks", "profiles"]) -> list[str]:
        directory = self.config_directory() / group
        if not directory.is_dir():
            raise ValueError(f"maa-cli 配置中找不到 {group} 目录。")
        names = set()
        for file in directory.iterdir():
            if file.suffix in _EXTENSIONS and file.is_file():
                try:
                    name = config_name(file.stem)
                except ValueError:
                    continue
                if name == file.stem:
                    names.add(name)
        return sorted(names)

    @trigger_field("cli.open_directory")
    async def open_directory(self) -> None:
        if sys.platform != "darwin":
            raise ValueError("在访达中打开配置目录需要 macOS。")
        directory = await asyncio.to_thread(self.config_directory, editable=True)
        if not directory.is_dir():
            raise ValueError("maa-cli 配置目录不存在。")
        result = await ProcessRunner.run_process(
            "/usr/bin/open", "-a", "Finder", str(directory), timeout=10
        )
        if result.returncode:
            raise ValueError("访达未能打开 maa-cli 配置目录。")
