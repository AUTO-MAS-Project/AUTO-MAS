"""Windows RDP environment diagnostics distinguish ownership from readiness."""

import sys
from contextlib import nullcontext
from pathlib import Path
from unittest import TestCase, skipUnless
from unittest.mock import patch


@skipUnless(sys.platform == "win32", "RDP environment detection is Windows-only")
class TestLocalRdpDetection(TestCase):
    def setUp(self):
        from app.utils.windows.local_rdp import system

        self.system = system
        self.managed_root = Path("C:/test/mas-rdp")
        self.native_dll = Path("C:/test/termsrv.dll")
        self.enterContext(
            patch.object(system, "_install_directory", return_value=self.managed_root)
        )
        self.enterContext(
            patch.object(system, "_service", return_value=nullcontext(None))
        )
        self.enterContext(
            patch.object(
                system.win32service,
                "QueryServiceStatus",
                return_value=(0, system.win32service.SERVICE_RUNNING),
            )
        )
        self.enterContext(patch.object(system, "_sessions", return_value=[]))
        self.enterContext(patch.object(system, "_versions", return_value=["1.2.3.4"]))
        self.enterContext(
            patch.object(system, "_system_dll", return_value=self.native_dll)
        )
        self.enterContext(patch.object(system, "transaction_root"))
        self.enterContext(patch.object(system, "pending_recovery", return_value=None))

    def checks(self, recovery_owner="unknown"):
        result = self.system.detect()
        self.assertIsNone(result["pendingRecovery"])
        self.assertFalse(result["externallyManaged"])
        self.assertEqual(result["recoveryOwnership"], recovery_owner)
        return {check["key"]: check for check in result["checks"]}

    def test_external_registration_defers_compatibility_but_reports_runtime_health(
        self,
    ):
        external = Path("C:/test/external-rdp/release/rdpwrap.dll")
        with (
            patch.object(self.system, "_dll_path", return_value=external),
            patch.object(
                Path,
                "is_file",
                side_effect=AssertionError("must not probe external files"),
            ),
            patch.object(
                self.system,
                "_versions",
                side_effect=AssertionError("not an AUTO-MAS deployment"),
            ),
        ):
            result = self.system.detect()

        self.assertTrue(result["externallyManaged"])
        self.assertEqual(result["recoveryOwnership"], "external")
        self.assertIsNone(result["pendingRecovery"])
        checks = {check["key"]: check for check in result["checks"]}
        self.assertEqual(checks["wrapper"]["status"], "ok")
        self.assertIn("其他程序管理", checks["wrapper"]["detail"])
        self.assertEqual(checks["term_service"]["status"], "ok")
        self.assertEqual(checks["listener"]["status"], "warning")
        self.assertEqual(checks["version"]["status"], "delegated")
        self.assertIn("未检测", checks["version"]["detail"])

    def test_unreadable_registration_is_not_reported_as_missing_or_external(self):
        with (
            patch.object(self.system, "_dll_path", side_effect=PermissionError),
            patch.object(Path, "is_file", return_value=False),
        ):
            check = self.checks()["wrapper"]

        self.assertNotEqual(check["status"], "ok")
        self.assertIn("读取权限", check["detail"])

    def test_missing_wrapper_remains_a_warning(self):
        with (
            patch.object(self.system, "_dll_path", return_value=self.native_dll),
            patch.object(Path, "is_file", return_value=False),
        ):
            check = self.checks()["wrapper"]

        self.assertEqual(check["status"], "warning")
        self.assertIn("未检测到", check["detail"])

    def test_native_registration_can_resume_owned_recovery_without_a_wrapper(self):
        with (
            patch.object(self.system, "_dll_path", return_value=self.native_dll),
            patch.object(Path, "is_file", lambda path: path == self.native_dll),
        ):
            self.checks(recovery_owner="windows")

    def test_readable_bundled_install_keeps_its_owner(self):
        managed = self.managed_root / "release" / "rdpwrap.dll"
        with (
            patch.object(self.system, "_dll_path", return_value=managed),
            patch.object(Path, "is_file", return_value=True),
            patch.object(self.system, "_ini_covers", return_value=False),
            patch.object(Path, "read_bytes", return_value=b"no matching version"),
        ):
            checks = self.checks(recovery_owner="auto-mas")
            result = self.system.detect()

        self.assertEqual(checks["wrapper"]["status"], "ok")
        self.assertIn("随包", checks["wrapper"]["detail"])
        self.assertEqual(checks["version"]["status"], "warning")
        self.assertIsNone(result["deployedTransactionId"])

    def test_deployed_bundled_install_reports_transaction_id(self):
        import uuid

        transaction = str(uuid.uuid4())
        managed = self.managed_root / transaction / "rdpwrap.dll"
        with (
            patch.object(self.system, "_dll_path", return_value=managed),
            patch.object(Path, "is_file", return_value=True),
            patch.object(self.system, "_ini_covers", return_value=True),
            patch.object(Path, "read_bytes", return_value=b"[1.2.3.4]\r\nA.X64=1\r\n"),
        ):
            result = self.system.detect()

        self.assertEqual(result["recoveryOwnership"], "auto-mas")
        self.assertEqual(result["deployedTransactionId"], transaction)

    def test_version_uncovered_flag_reflects_effective_bundled_ini(self):
        from app.utils.windows.local_rdp import bundled

        with (
            patch.object(self.system, "_dll_path", return_value=self.native_dll),
            patch.object(Path, "is_file", return_value=False),
        ):
            with patch.object(
                bundled,
                "effective_ini_bytes",
                return_value=b"[1.2.3.4]\r\nTest.X64=1\r\n",
            ):
                covered = self.system.detect()
            with patch.object(
                bundled,
                "effective_ini_bytes",
                return_value=b"[9.9.9.9]\r\nTest.X64=1\r\n",
            ):
                uncovered = self.system.detect()

        self.assertFalse(covered["versionUncovered"])
        self.assertTrue(uncovered["versionUncovered"])
        checks = {check["key"]: check for check in uncovered["checks"]}
        self.assertEqual(checks["version"]["status"], "warning")
        self.assertIn("尚未被 INI 覆盖", checks["version"]["detail"])
