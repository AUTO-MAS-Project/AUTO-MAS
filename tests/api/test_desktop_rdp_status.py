"""Exercise the existing desktop-only authorization boundary without reading Windows."""

from unittest import TestCase
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import desktop_session
from app.utils.windows.rdp_status import RdpStatus


class TestDesktopRdpStatus(TestCase):
    def test_only_local_authenticated_requests_can_read_status(self):
        app = FastAPI()
        app.include_router(desktop_session.router)
        endpoint = "/internal/execution-session/rdp-status"
        headers = {desktop_session.CONTROL_HEADER: "test"}
        status = RdpStatus("external", "running", "listening")
        with (
            patch.object(
                desktop_session, "authenticated", lambda token: token == "test"
            ),
            patch.object(
                desktop_session, "read_rdp_status", return_value=status
            ) as probe,
            TestClient(app, client=("127.0.0.1", 50000)) as local,
            TestClient(app, client=("192.0.2.1", 50000)) as remote,
        ):
            self.assertEqual(local.get(endpoint).status_code, 403)
            self.assertEqual(remote.get(endpoint, headers=headers).status_code, 403)
            self.assertEqual(local.post(endpoint, headers=headers).status_code, 405)
            self.assertNotIn(endpoint, app.openapi()["paths"])
            probe.assert_not_called()
            reply = local.get(endpoint, headers=headers)
            self.assertEqual(reply.status_code, 200)
            self.assertEqual(
                reply.json(),
                {
                    "ownership": "external",
                    "service": "running",
                    "listener": "listening",
                },
            )
            probe.assert_called_once_with()
