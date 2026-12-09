"""本机多用户 RDP 的账户与进程协议支持。"""

MUTEX_NAME = r"Global\AUTO-MAS-local-rdp"
CREDENTIAL_PREFIX = "AUTO-MAS/local-rdp/"

__all__ = ["CREDENTIAL_PREFIX", "MUTEX_NAME"]
