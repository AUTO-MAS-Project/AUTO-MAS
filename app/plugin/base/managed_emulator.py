"""受控模拟器专属的实际设置、配置守卫基准和稳定设置契约。"""

from abc import abstractmethod
from typing import TypeVar
from uuid import UUID

from app.config import LockTicket
from app.models.config.managed_emulator import (
    ManagedEmulatorDevice,
    ManagedEmulatorEntry,
)
from app.models.emulator import InstanceSettings

from .emulator import EmulatorControl

TManagedGame = TypeVar("TManagedGame", bound=ManagedEmulatorEntry, covariant=True)
TManagedDevice = TypeVar("TManagedDevice", bound=ManagedEmulatorDevice, covariant=True)


class ManagedEmulatorControl(EmulatorControl[TManagedGame, TManagedDevice]):
    """选择受控类型即提供完整设置能力，品牌负责实际读写及稳定性规则。"""

    @abstractmethod
    async def read_settings(self, uid: UUID) -> InstanceSettings:
        """读取真实实例设置与各字段状态，不以已保存的用户基准代替。"""

    @abstractmethod
    async def write_settings(
        self,
        uid: UUID,
        changes: dict[str, int],
        expected: dict[str, int | None] | None,
        *,
        ticket: LockTicket,
    ) -> dict[str, int]:
        """校验票据后写入实例，按品牌规则保留外部冲突检测。"""

    async def save_settings(
        self,
        uid: UUID,
        changes: dict[str, int],
        expected: dict[str, int | None] | None,
        *,
        ticket: LockTicket,
    ) -> InstanceSettings:
        """实际写入后更新用户基准，再读取真实结果；阶段失败原样反馈。"""
        await self.write_settings(uid, changes, expected, ticket=ticket)
        baselines = dict(self.config.info.baselines)
        baselines[str(uid)] = {**baselines.get(str(uid), {}), **changes}
        self.config.info.baselines = baselines
        await self.config.commit()
        return await self.read_settings(uid)

    async def capture_baseline(
        self, uid: UUID, *, ticket: LockTicket
    ) -> dict[str, int]:
        """将当前明确保存的设置采集为以后守卫采用的用户基准。"""
        self.check_subscription(uid, ticket)
        settings = await self.read_settings(uid)
        baseline = {
            name: field.value
            for name, field in settings.fields.items()
            if field.state == "saved" and field.value is not None
        }
        self.config.info.baselines = {**self.config.info.baselines, str(uid): baseline}
        await self.config.commit()
        return baseline

    @abstractmethod
    async def apply_stable_mode(self, uid: UUID, *, ticket: LockTicket) -> list[str]:
        """应用品牌定义的稳定设置，保持其原有触发时机与失败语义。"""
