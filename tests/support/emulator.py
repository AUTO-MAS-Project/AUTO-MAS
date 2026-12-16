"""测试受控模拟器的配置、操作提示和订阅，不接入厂商进程。"""

from app.models.emulator import DeviceInfo, DeviceStatus
from app.plugin.base.managed_emulator import ManagedEmulatorControl


class ProbeControl(ManagedEmulatorControl):
    async def unsupported(self, *args, **kwargs):
        raise NotImplementedError

    open = close = show = hide = minimize = maximize = unsupported
    launch_app = open_store = install_app = unsupported
    read_settings = write_settings = apply_stable_mode = unsupported
    refresh = create_instance = delete_instance = unsupported


class VendorBoundary:
    """只模拟外部设备列表和厂商操作失败。"""

    def __init__(self):
        self.fail_delete = False
        self.fail_query = False
        self.instances = {"0": "kept", "1": "removed"}

    async def delete_instance(self, index):
        if self.fail_delete:
            raise RuntimeError("ldconsole remove failed")
        self.instances.pop(index, None)

    async def create_instance(self, name):
        """与厂商控制台一样取最小的空闲原生编号。"""
        index = next(
            str(i)
            for i in range(len(self.instances) + 1)
            if str(i) not in self.instances
        )
        self.instances[index] = name or "new"
        return index

    async def getInfo(self, index):
        if self.fail_query:
            raise RuntimeError("device enumeration failed")
        return {
            key: DeviceInfo(title, DeviceStatus.OFFLINE, "")
            for key, title in self.instances.items()
        }


async def run_trigger(entry, field_name, *, timeout=2):
    """经真实配置触发器执行，与界面按钮走同一条路径。"""
    from app.config.core.manager import ConfigManager
    from app.core.background_tasks import BackgroundTaskRegistry

    background = BackgroundTaskRegistry()
    dispatcher = ConfigManager()
    dispatcher.initialize_triggers(background, max_running=2)
    try:
        task = dispatcher.submit_trigger(
            entry, group="action", field=field_name, value=True
        )
        assert task is not None
        group = background.get_group("config-triggers")
        assert group is not None
        assert await group.drain(timeout)
        return background.public_result(task)
    finally:
        await dispatcher.shutdown_triggers()
        await background.shutdown(timeout=2)
