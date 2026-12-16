"""Unit tests for the remote desktop agent API and local controller client."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

try:
    from fastapi.testclient import TestClient
    from agent import app as agent_app_module

    _FASTAPI_AVAILABLE = True
    _FASTAPI_SKIP_REASON = ""
except Exception as _exc:
    TestClient = None  # type: ignore[assignment]
    agent_app_module = None  # type: ignore[assignment]
    _FASTAPI_AVAILABLE = False
    _FASTAPI_SKIP_REASON = f"Local FastAPI/Starlette unavailable: {_exc}"

from agent.config import AgentSettings
from agent.desktop_info import collect_desktop_info
from agent.stock_automation import read_cell_value
from controller.client import (
    RemoteDesktopClient,
    _load_dotenv_file,
    _save_users_outputs,
    run_stage3_watch,
    wait_until_user_logged_out,
)
from controller.db_client import (
    close_uam_via_sp,
    map_sql_request_to_agent_user,
    normalize_odbc_conn_str,
)
from controller.portal_client import map_portal_request_to_agent_user


def _make_settings(tmp_dir: Path, api_key: str = "secret-key") -> AgentSettings:
    logs_dir = tmp_dir / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    return AgentSettings(
        api_key=api_key,
        exe_path=str(tmp_dir / "StockManagementSystem.exe"),
        sms_user="",
        sms_pass="",
        host="127.0.0.1",
        port=8765,
        logs_dir=logs_dir,
    )


@unittest.skipUnless(_FASTAPI_AVAILABLE, _FASTAPI_SKIP_REASON)
class TestAgentAPI(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.settings = _make_settings(Path(self.tmp.name))
        agent_app_module.app.dependency_overrides[agent_app_module.get_settings] = (
            lambda: self.settings
        )
        self.client = TestClient(agent_app_module.app)

    def tearDown(self) -> None:
        agent_app_module.app.dependency_overrides.clear()
        self.tmp.cleanup()

    def test_health_no_auth_required(self) -> None:
        resp = self.client.get("/health")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {"status": "ok"})

    def test_missing_or_invalid_api_key_rejected(self) -> None:
        resp = self.client.get("/users")
        self.assertEqual(resp.status_code, 401)
        resp_bad = self.client.get("/users", headers={"X-API-Key": "wrong"})
        self.assertEqual(resp_bad.status_code, 401)

    def test_desktop_info_authorized(self) -> None:
        fake_info = {"machine": {"hostname": "FOXIN-PC"}, "application": {}, "database": {}}
        with patch("agent.app.collect_desktop_info", return_value=fake_info) as mock_info:
            resp = self.client.get("/desktop-info", headers={"X-API-Key": "secret-key"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), fake_info)
        mock_info.assert_called_once_with(self.settings)

    def test_list_users_authorized(self) -> None:
        fake_users = [{"UserID": "balaji", "UserName": "Shreeji Balaji"}]
        with patch("agent.app.extract_users", return_value=fake_users) as mock_extract:
            resp = self.client.get("/users?refresh=false", headers={"X-API-Key": "secret-key"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {"count": 1, "users": fake_users})
        mock_extract.assert_called_once_with(self.settings, refresh=False)

    def test_create_user_validation_and_dispatch(self) -> None:
        bad = self.client.post(
            "/users",
            headers={"X-API-Key": "secret-key"},
            json={
                "user_id": "u1",
                "user_name": "User One",
                "password": "pw",
                "enabled": "INVALID",
            },
        )
        self.assertEqual(bad.status_code, 422)

        expected = {"status": "created", "created": True, "verified": True}
        with patch("agent.app.create_user", return_value=expected) as mock_create:
            ok = self.client.post(
                "/users",
                headers={"X-API-Key": "secret-key"},
                json={
                    "user_id": "u1",
                    "user_name": "User One",
                    "password": "pw",
                    "enabled": "Y",
                    "role": "Normal",
                    "email": "u1@example.com",
                },
            )
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(ok.json(), expected)
        mock_create.assert_called_once()


class TestControllerClient(unittest.TestCase):
    def setUp(self) -> None:
        captured: list[tuple[str, str, str | None, dict | None]] = []
        self.captured = captured

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                captured.append(("GET", self.path, self.headers.get("X-API-Key"), None))
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                if self.path.startswith("/users"):
                    body = {"count": 1, "users": [{"UserID": "balaji"}]}
                elif self.path == "/desktop-info":
                    body = {"machine": {"hostname": "FOXIN-PC"}}
                else:
                    body = {"status": "ok"}
                self.wfile.write(json.dumps(body).encode("utf-8"))

            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                captured.append(("POST", self.path, self.headers.get("X-API-Key"), payload))
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "created"}).encode("utf-8"))

            def log_message(self, format, *args):  # noqa: A002
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        host, port = self.server.server_address
        self.client = RemoteDesktopClient(f"http://{host}:{port}", api_key="test-key")

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def test_client_requests_and_outputs(self) -> None:
        self.assertEqual(self.client.health(), {"status": "ok"})
        self.assertEqual(self.client.desktop_info(), {"machine": {"hostname": "FOXIN-PC"}})
        self.assertEqual(self.client.list_users()["count"], 1)
        res = self.client.create_user(
            user_id="new1",
            user_name="New One",
            password="pw",
            enabled="Y",
            role="Normal",
        )
        self.assertEqual(res, {"status": "created"})
        self.assertEqual(self.captured[-1][0], "POST")
        self.assertEqual(self.captured[-1][2], "test-key")
        self.assertEqual(self.captured[-1][3]["user_id"], "new1")

    def test_dotenv_and_save_outputs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            env_file = tmp_path / ".env"
            env_file.write_text('TEST_AGENT_KEY="abc123"\n', encoding="utf-8")
            with patch.dict("os.environ", {}, clear=False):
                _load_dotenv_file(env_file)
                import os

                self.assertEqual(os.environ.get("TEST_AGENT_KEY"), "abc123")

            with patch("controller.client.OUTPUT_DIR", tmp_path / "output"):
                _save_users_outputs([{"UserID": "balaji", "Enabled": "Y"}])
                self.assertTrue((tmp_path / "output" / "users.json").exists())
                self.assertTrue((tmp_path / "output" / "users.csv").exists())


class TestAutomationHelpers(unittest.TestCase):
    def test_read_cell_value_fallbacks(self) -> None:
        class ValueCell:
            class iface_value:
                CurrentValue = "balaji"

        class LegacyCell:
            def legacy_properties(self):
                return {"Value": "Administrator"}

        class TextCell:
            def window_text(self):
                return "Y"

        self.assertEqual(read_cell_value(ValueCell()), "balaji")
        self.assertEqual(read_cell_value(LegacyCell()), "Administrator")
        self.assertEqual(read_cell_value(TextCell()), "Y")

    def test_collect_desktop_info_shape(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            settings = _make_settings(Path(tmp))
            with patch("agent.desktop_info.find_app_pid", return_value=None):
                with patch("agent.desktop_info._running_app_processes", return_value=[]):
                    info = collect_desktop_info(settings)
            self.assertIn("machine", info)
            self.assertIn("application", info)
            self.assertIn("database", info)
            self.assertFalse(info["application"]["executable"]["exists"])

    def test_map_portal_request_to_agent_user(self) -> None:
        sample = {
            "first_name": "Super",
            "last_name": "Admin",
            "employee_ad_id": "SuperAdmin   ",
            "department": "Quality Control",
            "job_location": "INDORE",
            "email": "super.real@swastisolutions.com",
            "approval_status": "Pending",
            "systems": [{"system_role": "Admin"}],
        }
        mapped = map_portal_request_to_agent_user(
            sample, default_password="pw1", email_domain="serum.local"
        )
        self.assertEqual(mapped["user_id"], "SuperAdmin")
        self.assertEqual(mapped["user_name"], "Super Admin")
        self.assertEqual(mapped["address"], "Quality Control, INDORE")
        self.assertEqual(mapped["role"], "Administrator")
        self.assertEqual(mapped["enabled"], "Y")
        self.assertEqual(mapped["email"], "super.real@swastisolutions.com")
        self.assertEqual(mapped["password"], "pw1")

        normal_sample = {
            "first_name": "Riya",
            "last_name": "Sharma",
            "employee_ad_id": "NA",
            "department": "NA",
            "job_location": "PUNE",
            "approval_status": "Rejected",
            "systems": [{"system_role": "Operator"}],
        }
        mapped2 = map_portal_request_to_agent_user(normal_sample)
        self.assertEqual(mapped2["user_id"], "riyasharma")
        self.assertEqual(mapped2["address"], "PUNE")
        self.assertEqual(mapped2["role"], "Normal")
        self.assertEqual(mapped2["enabled"], "N")

    def test_sql_conn_normalize_and_mapping(self) -> None:
        raw = "SERVER=185.131.55.105,1433\\MSSQLSERVER2019;Initial Catalog=Encube_PRD_Server;uid=uamuser;pwd=secret;"
        norm = normalize_odbc_conn_str(raw)
        self.assertIn("DRIVER={SQL Server}", norm)
        self.assertIn("SERVER=185.131.55.105,1433", norm)
        self.assertIn("DATABASE=Encube_PRD_Server", norm)
        self.assertIn("UID=uamuser", norm)
        self.assertIn("PWD=secret", norm)

        sql_row = {
            "Parentid": "UP000005338",
            "Childid": "UC000005485",
            "RequestCategory": "APPLICATIONS",
            "location": "MUMBAI",
            "RequestType": "Creation",
            "ADdocid": "Nitin.s",
            "FirstName": "Nitin",
            "LastName": "Shastri",
            "Department": "Information Technology",
            "JobLocation": "MUMBAI",
            "UserHODemailid": "jayesh.mishra@swastisolutions.com",
            "systemRole": "Operator",
        }
        mapped = map_sql_request_to_agent_user(sql_row, default_password="pw1")
        self.assertEqual(mapped["user_id"], "Nitin.s")
        self.assertEqual(mapped["user_name"], "Nitin Shastri")
        self.assertEqual(mapped["address"], "Information Technology, MUMBAI")
        self.assertEqual(mapped["email"], "jayesh.mishra@swastisolutions.com")
        self.assertEqual(mapped["role"], "Normal")
        self.assertEqual(mapped["enabled"], "Y")
        self.assertEqual(mapped["password"], "pw1")

    def test_run_stage3_watch_processes_once_and_cools_down(self) -> None:
        sample_row = {
            "Parentid": "UP000005338",
            "Childid": "UC000005485",
            "RequestCategory": "APPLICATIONS",
            "location": "MUMBAI",
            "RequestType": "Creation",
            "ADdocid": "Nitin.s",
            "FirstName": "Nitin",
            "LastName": "Shastri",
            "Department": "IT",
            "JobLocation": "MUMBAI",
            "UserHODemailid": "hod@example.com",
            "systemid": "EEI/QC/083",
            "systemname": "DENSITY METER",
            "systemRole": "Operator",
        }
        mock_client = unittest.mock.MagicMock()
        mock_client.app_status.return_value = {"running": False, "logged_in": False, "state": "not_running"}
        mock_client.create_user.return_value = {"status": "created", "verified": True}

        with tempfile.TemporaryDirectory() as tmp:
            with (
                patch("controller.client.OUTPUT_DIR", Path(tmp)),
                patch("controller.client.fetch_stage3_pending_requests", return_value=[sample_row]),
                patch("controller.client.resolve_stage3_approver", return_value="ApplicationAdmin1"),
                patch(
                    "controller.client.close_uam_via_sp",
                    return_value={"status": "closed_via_sp", "remark": "Serum Automation Agent"},
                ) as mock_close,
                patch("controller.client.time.sleep"),
            ):
                outcomes = run_stage3_watch(
                    conn_str="SERVER=x;",
                    client=mock_client,
                    agent_url="http://127.0.0.1:8765",
                    max_cycles=2,
                    interval_seconds=1,
                    retry_cooldown_seconds=300,
                    close_method="sp",
                )

        self.assertEqual(len(outcomes), 1)
        mock_client.create_user.assert_called_once()
        mock_close.assert_called_once()
        self.assertEqual(outcomes[0]["uam_closure"]["status"], "closed_via_sp")
        self.assertEqual(outcomes[0]["uam_closure"]["remark"], "Serum Automation Agent")

    def test_close_uam_via_sp_executes_proc_with_style_106_date(self) -> None:
        mock_conn = unittest.mock.MagicMock()
        mock_cursor = mock_conn.__enter__.return_value.cursor.return_value
        sample_row = {
            "Parentid": "UP000005338",
            "Childid": "UC000005485",
            "RequestCategory": "APPLICATIONS",
            "location": "MUMBAI",
            "ADdocid": "Nitin.s",
            "UserHODemailid": "hod@example.com",
        }
        dt = datetime(2026, 12, 15, 15, 45, 0)
        with patch("pyodbc.connect", return_value=mock_conn):
            res = close_uam_via_sp(
                "SERVER=185.131.55.105,1433;Initial Catalog=Encube_PRD_Server;uid=u;pwd=p;",
                sql_row=sample_row,
                app_username="Nitin.s",
                app_password="pw1",
                created_by="ApplicationAdmin1",
                remark="Serum Automation Agent",
                action_dt=dt,
            )

        self.assertEqual(res["status"], "closed_via_sp")
        self.assertEqual(res["created_on"], "15 Dec 2026")
        self.assertEqual(res["remark"], "Serum Automation Agent")
        mock_cursor.execute.assert_called_once()
        exec_sql, params = mock_cursor.execute.call_args[0]
        self.assertIn("EXEC [dbo].[USP_uamclosure]", exec_sql)
        self.assertEqual(params[11], "Serum Automation Agent")
        self.assertEqual(params[12], "ApplicationAdmin1")
        self.assertEqual(params[13], "15 Dec 2026")
        mock_conn.__enter__.return_value.commit.assert_called_once()

    def test_run_stage3_watch_closes_when_already_exists_with_remark(self) -> None:
        sample_row = {
            "Parentid": "UP000005338",
            "Childid": "UC000005485",
            "RequestCategory": "APPLICATIONS",
            "location": "MUMBAI",
            "RequestType": "Creation",
            "ADdocid": "Nitin.s",
            "FirstName": "Nitin",
            "LastName": "Shastri",
            "Department": "IT",
            "JobLocation": "MUMBAI",
            "UserHODemailid": "hod@example.com",
            "systemid": "EEI/QC/083",
            "systemname": "DENSITY METER",
            "systemRole": "Operator",
        }
        mock_client = unittest.mock.MagicMock()
        mock_client.app_status.return_value = {"running": False, "logged_in": False, "state": "not_running"}
        mock_client.create_user.return_value = {"status": "already_exists", "created": False, "verified": True}

        with tempfile.TemporaryDirectory() as tmp:
            with (
                patch("controller.client.OUTPUT_DIR", Path(tmp)),
                patch("controller.client.fetch_stage3_pending_requests", return_value=[sample_row]),
                patch("controller.client.resolve_stage3_approver", return_value="ApplicationAdmin1"),
                patch(
                    "controller.client.close_uam_via_sp",
                    return_value={"status": "closed_via_sp"},
                ) as mock_close,
            ):
                outcomes = run_stage3_watch(
                    conn_str="SERVER=x;",
                    client=mock_client,
                    agent_url="http://127.0.0.1:8765",
                    once=True,
                    close_method="sp",
                )

        self.assertEqual(len(outcomes), 1)
        mock_close.assert_called_once()
        self.assertEqual(
            mock_close.call_args.kwargs["remark"],
            "Serum Automation Agent (User already exists in Stock Management System)",
        )

    def test_wait_until_user_logged_out_and_watch_waits_for_logout(self) -> None:
        mock_client = unittest.mock.MagicMock()
        mock_client.app_status.side_effect = [
            {"running": True, "logged_in": True, "state": "logged_in", "open_windows": ["frm_Main"]},
            {"running": True, "logged_in": False, "state": "login_screen", "open_windows": ["frm_Login"]},
        ]
        with patch("controller.client.time.sleep"):
            final_status = wait_until_user_logged_out(mock_client, poll_interval=1)
        self.assertFalse(final_status["logged_in"])
        self.assertEqual(mock_client.app_status.call_count, 2)

        sample_row = {
            "Parentid": "UP000005338",
            "Childid": "UC000005485",
            "RequestCategory": "APPLICATIONS",
            "location": "MUMBAI",
            "RequestType": "Creation",
            "ADdocid": "Nitin.s",
            "FirstName": "Nitin",
            "LastName": "Shastri",
            "Department": "IT",
            "JobLocation": "MUMBAI",
            "UserHODemailid": "hod@example.com",
            "systemid": "EEI/QC/083",
            "systemname": "DENSITY METER",
            "systemRole": "Operator",
        }
        watch_client = unittest.mock.MagicMock()
        # Cycle 1: user is logged in -> skips; Cycle 2: user logged out -> proceeds.
        watch_client.app_status.side_effect = [
            {"running": True, "logged_in": True, "state": "logged_in", "open_windows": ["frm_Main"]},
            {"running": False, "logged_in": False, "state": "not_running", "open_windows": []},
            {"running": False, "logged_in": False, "state": "not_running", "open_windows": []},
        ]
        watch_client.create_user.return_value = {"status": "created", "verified": True}

        with tempfile.TemporaryDirectory() as tmp:
            with (
                patch("controller.client.OUTPUT_DIR", Path(tmp)),
                patch("controller.client.fetch_stage3_pending_requests", return_value=[sample_row]),
                patch("controller.client.resolve_stage3_approver", return_value="ApplicationAdmin1"),
                patch("controller.client.close_uam_via_sp", return_value={"status": "closed_via_sp"}),
                patch("controller.client.time.sleep"),
            ):
                outcomes = run_stage3_watch(
                    conn_str="SERVER=x;",
                    client=watch_client,
                    agent_url="http://127.0.0.1:8765",
                    max_cycles=2,
                    interval_seconds=1,
                    close_method="sp",
                    wait_for_logout=True,
                )
        self.assertEqual(len(outcomes), 1)
        watch_client.create_user.assert_called_once()


if __name__ == "__main__":
    unittest.main()
