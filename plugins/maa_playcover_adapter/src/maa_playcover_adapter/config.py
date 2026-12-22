import os
import shutil
import sys
from pathlib import Path
from typing import Annotated, Literal

from auto_mas_core import (
    ConfigCollection,
    ConfigGroup,
    DeclarativeBlock,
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


class PlayCoverUserConfig(UserEntry):
    ui_blocks = (DeclarativeBlock(("info", "task")),)

    class Task(ConfigGroup):
        selection: Annotated[
            str, select(option_source="tasks", depends_on={"configUid": "$uid"})
        ] = Field(default="@saved", description="任务或实例")
        dry_run: bool = Field(default=False, description="仅校验配置")

    task: Task = Field(default_factory=Task, description="任务")


class PlayCoverConfig(ScriptEntry):
    ui_blocks = (DeclarativeBlock(("info", "project")),)

    class Project(ConfigGroup):
        game: Annotated[Literal["M9A", "MaaEnd"], select()] = Field(
            default="M9A", description="专项"
        )
        directory: Annotated[FolderPath, ui(action_ref="project.open_directory")] = (
            Field(default=None, description="运行目录或应用包")
        )
        open_directory: Trigger = Field(
            default=None, description="在访达中打开配置目录"
        )
        timeout_minutes: int = Field(default=120, ge=1, description="运行时限（分钟）")

    project: Project = Field(default_factory=Project, description="PlayCover")
    users: ConfigCollection[PlayCoverUserConfig] = collection(PlayCoverUserConfig)

    @trigger_field("project.open_directory")
    async def open_directory(self) -> None:
        if sys.platform != "darwin":
            raise ValueError("在访达中打开配置目录需要 macOS。")
        if self.project.game == "MaaEnd":
            from .maaend import saved_config_path

            directory = saved_config_path().parent
        else:
            directory = self.runtime_directory() / "config"
        if not directory.is_dir():
            raise ValueError(f"请先在 {self.project.game} 中保存原生配置。")
        result = await ProcessRunner.run_process(
            "/usr/bin/open", "-a", "Finder", str(directory), timeout=10
        )
        if result.returncode:
            raise ValueError("访达未能打开原生配置目录。")

    def runtime_directory(self) -> Path:
        choice = self.project.game
        if self.project.directory:
            candidates = [self.project.directory]
        else:
            env = os.getenv("M9A_HOME" if choice == "M9A" else "MAAEND_HOME")
            candidates = [Path(env).expanduser()] if env else []
            if choice == "M9A" and (binary := shutil.which("m9a")):
                candidates.append(Path(binary).resolve().parent)
            for apps in (Path("/Applications"), Path.home() / "Applications"):
                candidates += [apps / (choice + ".app"), apps / choice]
        for path in candidates:
            root = path / "Contents/MacOS" if path.suffix.lower() == ".app" else path
            if (root / "interface.json").is_file() and (root / choice).is_file():
                return root.resolve()
        raise ValueError(
            f"请在托管设置中选择含有 {choice} 和 interface.json 的 macOS 运行目录。"
        )
