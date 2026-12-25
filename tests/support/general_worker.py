"""运行真实 stdio 子执行器，仅替代外部脚本进程及其等待时间。"""

import asyncio
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock

from app.execution_session import worker_entry

load = worker_entry._import_plugin_class
sleep = asyncio.sleep


async def launch(manager, path, *args, **kwargs):
    root = Path(path).parent
    native = root / "settings.ini"
    contents = native.read_text()
    with (root / "observed").open("a") as stream:
        stream.write(contents + "\n")
    native.write_text(contents + " edited")
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")
    retry_once = root / "retry-once"
    if retry_once.is_file():
        verdict = "DONE" if retry_once.read_text() else "FAIL"
        retry_once.write_text("failed")
        with (root / "run.log").open("a") as log:
            if verdict == "DONE":
                log.write(f"{stamp} running\n")
            log.write(f"{stamp} {verdict}\n")
    else:
        (root / "run.log").write_text(f"{stamp} DONE\n")


def load_adapter(spec):
    adapter = load(spec)
    from app.task.general import AutoProxy

    AutoProxy.ProcessManager.open_process = launch
    AutoProxy.ProcessManager.kill = AsyncMock()
    AutoProxy.process.kill_process = AsyncMock()
    from types import SimpleNamespace

    AutoProxy.asyncio = SimpleNamespace(**vars(asyncio))
    AutoProxy.asyncio.sleep = lambda delay: sleep(min(delay, 0.02))
    return adapter


if __name__ == "__main__":
    worker_entry._import_plugin_class = load_adapter
    worker_entry.main()
