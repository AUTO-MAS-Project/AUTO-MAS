"""Declarative AUTO-MAS configuration for an AzurPilot WebUI instance."""

from __future__ import annotations

from typing import Annotated

from auto_mas_core import (
    ConfigCollection,
    ConfigGroup,
    ScriptEntry,
    UserEntry,
    collection,
    ui,
)
from pydantic import Field


class AzurPilotUserConfig(UserEntry):
    """A logical AzurPilot instance, not a copy of AzurPilot's JSON config."""

    class AccountInfo(UserEntry.Info):
        instance: str = Field(default="ap", min_length=1, description="AP instance name")
        task: str = Field(default="alas", description="AP task name; empty uses Run.Task")

    info: AccountInfo = Field(default_factory=AccountInfo, description="AzurPilot instance")


class AzurPilotScriptConfig(ScriptEntry):
    """Connection and lifecycle settings for the AP WebUI gateway."""

    class RuntimeConfig(ConfigGroup):
        RootPath: str = Field(default="", description="AzurPilot checkout or installation path")
        Host: str = Field(default="127.0.0.1", description="AP WebUI host")
        Port: int = Field(default=25548, ge=1, le=65535, description="AP WebUI port")
        Key: Annotated[str, ui(secret=True)] = Field(default="", description="AP WebUI key")
        LaunchOnDemand: bool = Field(default=True, description="Launch AP when it is unavailable")
        StartupTimeoutSeconds: int = Field(default=120, ge=1, le=900)

    class RunConfig(ConfigGroup):
        Task: str = Field(default="alas", description="Default AP task")
        StopAfterRun: bool = Field(default=True, description="Stop the AP instance after the run")
        PollIntervalSeconds: float = Field(default=2.0, ge=0.2, le=60.0)
        TimeoutSeconds: int = Field(default=0, ge=0, le=86_400, description="0 means no run timeout")

    Runtime: RuntimeConfig = Field(default_factory=RuntimeConfig, description="WebUI connection")
    Run: RunConfig = Field(default_factory=RunConfig, description="Execution lifecycle")
    users: ConfigCollection[AzurPilotUserConfig] = collection(AzurPilotUserConfig)


__all__ = ["AzurPilotScriptConfig", "AzurPilotUserConfig"]
