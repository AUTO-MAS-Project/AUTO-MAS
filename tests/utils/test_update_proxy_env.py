"""进程级更新代理隔离：真实子进程只继承各自应有的环境。"""

import json
import os
import subprocess
import sys
import unittest
from unittest.mock import patch

import httpx

from app import update_proxy_env
from app.utils.common.proxy_env import proxy_environment

_MARKER = "AUTO_MAS_UPDATE_PROXY_BASELINE"
_UPDATE_PROXY = "http://127.0.0.1:12450"
_BYPASS = "127.0.0.1,localhost,::1"


def _child_proxy(env: dict[str, str] | None = None) -> dict[str, str | None]:
    raw = subprocess.check_output(
        [
            sys.executable,
            "-c",
            "import json, os; print(json.dumps({k: os.getenv(k) for k in "
            "('HTTP_PROXY', 'HTTPS_PROXY', 'NO_PROXY', 'http_proxy', 'https_proxy', 'no_proxy', 'AUTO_MAS_UPDATE_PROXY_BASELINE')}))",
        ],
        env=env,
        text=True,
    )
    return json.loads(raw)


class UpdateProxyIsolationTests(unittest.TestCase):
    def test_only_update_child_retains_mas_proxy(self):
        inherited = {
            key: os.environ[key] for key in ("SYSTEMROOT", "PATH") if key in os.environ
        }
        for baseline, bypass in (
            ({}, _BYPASS),
            (
                {"HTTPS_PROXY": "http://ambient.example", "NO_PROXY": "internal"},
                f"internal,{_BYPASS}",
            ),
            ({"NO_PROXY": "*"}, "*"),
            (
                {"no_proxy": "internal,localhost"},
                "internal,localhost,127.0.0.1,::1",
            ),
        ):
            with (
                self.subTest(baseline=baseline),
                patch.dict(os.environ, inherited, clear=True),
            ):
                os.environ.update(
                    {
                        "HTTP_PROXY": _UPDATE_PROXY,
                        "HTTPS_PROXY": _UPDATE_PROXY,
                        "NO_PROXY": _BYPASS,
                        _MARKER: json.dumps(baseline),
                    }
                )
                update_proxy_env.isolate_runtime_update_proxy()
                game = _child_proxy()
                for proxy_url in (_UPDATE_PROXY, "http://127.0.0.1:12451"):
                    update = _child_proxy(proxy_environment(httpx.Proxy(proxy_url)))
                    self.assertEqual(update["http_proxy"], proxy_url)
                    self.assertEqual(update["https_proxy"], proxy_url)
                    self.assertIsNone(update[_MARKER])
                self.assertEqual(game["HTTPS_PROXY"], baseline.get("HTTPS_PROXY"))
                self.assertEqual(game["NO_PROXY"], bypass)
                self.assertIsNone(game["HTTP_PROXY"])
                if "no_proxy" in baseline:
                    self.assertEqual(game["no_proxy"], bypass)
                self.assertIsNone(game[_MARKER])
                self.assertEqual(os.environ.get("PATH"), inherited.get("PATH"))
                self.assertEqual(_child_proxy(), game)

    def test_standalone_keeps_system_proxy(self):
        with patch.dict(os.environ, {"HTTP_PROXY": "http://ambient.example"}, clear=True):
            update_proxy_env.isolate_runtime_update_proxy()
            self.assertEqual(os.environ["HTTP_PROXY"], "http://ambient.example")
            self.assertIsNone(proxy_environment(None))


if __name__ == "__main__":
    unittest.main()
