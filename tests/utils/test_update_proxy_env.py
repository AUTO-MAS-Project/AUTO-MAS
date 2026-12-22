"""进程级更新代理隔离：真实子进程只继承各自应有的环境。"""

import json
import os
import subprocess
import sys
import unittest
from unittest.mock import patch

from app import update_proxy_env

_MARKER = "AUTO_MAS_UPDATE_PROXY_BASELINE"
_UPDATE_PROXY = "http://127.0.0.1:12450"


def _child_proxy(env: dict[str, str] | None = None) -> dict[str, str | None]:
    raw = subprocess.check_output(
        [
            sys.executable,
            "-c",
            "import json, os; print(json.dumps({k: os.getenv(k) for k in "
            "('HTTP_PROXY', 'HTTPS_PROXY', 'NO_PROXY', 'AUTO_MAS_UPDATE_PROXY_BASELINE')}))",
        ],
        env=env,
        text=True,
    )
    return json.loads(raw)


class UpdateProxyIsolationTests(unittest.TestCase):
    def test_only_update_child_retains_mas_proxy(self):
        inherited = {key: os.environ[key] for key in ("SYSTEMROOT", "PATH") if key in os.environ}
        for baseline in (
            {},
            {"HTTPS_PROXY": "http://ambient.example", "NO_PROXY": "internal"},
        ):
            with (
                self.subTest(baseline=baseline),
                patch.dict(os.environ, inherited, clear=True),
                patch.object(update_proxy_env, "_update_proxy", {}),
            ):
                os.environ.update(
                    {
                        "HTTP_PROXY": _UPDATE_PROXY,
                        "HTTPS_PROXY": _UPDATE_PROXY,
                        "NO_PROXY": "127.0.0.1,localhost,::1",
                        _MARKER: json.dumps(baseline),
                    }
                )
                update_proxy_env.isolate_runtime_update_proxy()
                game = _child_proxy()
                dependency_env = update_proxy_env.update_dependency_environment()
                self.assertIsNotNone(dependency_env)
                update = _child_proxy(dependency_env)
                self.assertEqual(game["HTTPS_PROXY"], baseline.get("HTTPS_PROXY"))
                self.assertEqual(game["NO_PROXY"], baseline.get("NO_PROXY"))
                self.assertIsNone(game["HTTP_PROXY"])
                self.assertEqual(update["HTTP_PROXY"], _UPDATE_PROXY)
                self.assertEqual(update["HTTPS_PROXY"], _UPDATE_PROXY)
                self.assertEqual(update["NO_PROXY"], "127.0.0.1,localhost,::1")
                self.assertIsNone(game[_MARKER])
                self.assertIsNone(update[_MARKER])
                self.assertEqual(os.environ.get("PATH"), inherited.get("PATH"))

    def test_standalone_keeps_system_proxy(self):
        with patch.dict(os.environ, {"HTTP_PROXY": "http://ambient.example"}, clear=True):
            update_proxy_env.isolate_runtime_update_proxy()
            self.assertEqual(os.environ["HTTP_PROXY"], "http://ambient.example")
            self.assertIsNone(update_proxy_env.update_dependency_environment())


if __name__ == "__main__":
    unittest.main()
