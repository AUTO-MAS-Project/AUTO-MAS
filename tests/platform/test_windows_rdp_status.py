from unittest import TestCase

from app.utils.windows.rdp_status import _registered_owner


class TestRdpRegistration(TestCase):
    def test_classifies_native_and_external_registrations_without_probing_files(self):
        system, windows = r"C:\Windows\System32", r"C:\Windows"
        self.assertEqual(
            _registered_owner(r"c:\windows\SYSTEM32\termsrv.dll", system, windows),
            "windows",
        )
        self.assertEqual(
            _registered_owner(
                r'"C:\Program Files\RdpManager\transport.dll"', system, windows
            ),
            "external",
        )

    def test_unknown_is_not_a_pass(self):
        system, windows = r"C:\Windows\System32", r"C:\Windows"
        for path in (
            "",
            "transport.dll",
            r"\\server\share\transport.dll",
            r"C:\Windows\other.dll",
            r"C:\Program Files\other\termsrv.dll",
        ):
            with self.subTest(path=path):
                self.assertEqual(_registered_owner(path, system, windows), "unknown")
