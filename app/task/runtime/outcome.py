"""任务终态及下载未确认的跨进程传播。"""

import asyncio

from app.execution_session.errors import SessionUnavailable
from app.execution_session.protocol import Frame


def terminal(error: BaseException | None, cancelled: bool) -> Frame:
    from app.utils.common.fluxdown_cli import FluxdownCancelUnconfirmed

    if isinstance(error, FluxdownCancelUnconfirmed):
        code = "fluxdown_cancel_unconfirmed"
    elif error is not None:
        code = "error"
    else:
        code = "cancelled" if cancelled else "ok"
    return {"type": "terminal", "code": code, "message": str(error) if error else ""}


def check_terminal(frame: Frame) -> None:
    from app.utils.common.fluxdown_cli import FluxdownCancelUnconfirmed

    match frame["code"]:
        case "ok":
            return
        case "cancelled":
            raise asyncio.CancelledError
        case "fluxdown_cancel_unconfirmed":
            raise FluxdownCancelUnconfirmed(frame["message"])
        case _:
            raise SessionUnavailable(frame["message"] or "执行器异常退出")
