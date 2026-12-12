"""显式设备订阅及即将移除的旧配置读取入口。"""

from app.task.game import acquire_configured_device, game_device_id, game_target_id

__all__ = ["acquire_configured_device", "game_target_id", "game_device_id"]
