"""发行包内的只读入口。首装尚无现役解释器，不能依赖候选源码或业务进程。"""

import asyncio
import sys

from app.plugin import release_query, solver_input

if __name__ == "__main__":
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    if sys.argv[1:2] == ["solver-input"]:
        raise SystemExit(solver_input.main(sys.argv[2:]))
    raise SystemExit(asyncio.run(release_query.main()))
