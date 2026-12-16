"""Local controller client to inspect and trigger automation on the remote desktop."""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

CONTROLLER_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = CONTROLLER_DIR.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from controller.db_client import (
    close_uam_via_sp,
    fetch_stage3_pending_requests,
    map_sql_request_to_agent_user,
    resolve_stage3_approver,
)
from controller.portal_client import (
    close_uam_and_approve,
    fetch_creation_request_detail,
    list_creation_requests,
    map_portal_request_to_agent_user,
)

OUTPUT_DIR = PROJECT_ROOT / "output"


def _log(msg: str) -> None:
    print(f"[controller] {msg}", flush=True)


def _load_dotenv_file(env_path: Path) -> None:
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        os.environ.setdefault(key.strip(), val.strip().strip('"').strip("'"))


class RemoteDesktopClient:
    """HTTP client for the Stock Management desktop agent (stdlib-only)."""

    def __init__(self, base_url: str, api_key: str, timeout: int = 120) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout

    def _request(self, method: str, path: str, payload: dict[str, Any] | None = None) -> Any:
        url = f"{self.base_url}{path}"
        headers = {"X-API-Key": self.api_key, "Accept": "application/json"}
        data: bytes | None = None
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"

        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"Agent HTTP {exc.code} on {path}: {body}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"Cannot reach agent at {url}: {exc.reason}") from exc

    def health(self) -> dict[str, Any]:
        return self._request("GET", "/health")

    def app_status(self) -> dict[str, Any]:
        return self._request("GET", "/app-status")

    def app_logout(self) -> dict[str, Any]:
        return self._request("POST", "/app-logout")

    def desktop_info(self) -> dict[str, Any]:
        return self._request("GET", "/desktop-info")

    def list_users(self, refresh: bool = True) -> dict[str, Any]:
        flag = "true" if refresh else "false"
        return self._request("GET", f"/users?refresh={flag}")

    def dropdowns(self) -> dict[str, Any]:
        return self._request("GET", "/users/dropdowns")

    def create_user(
        self,
        *,
        user_id: str,
        user_name: str,
        password: str,
        address: str = "",
        email: str = "",
        enabled: str = "Y",
        role: str = "Administrator",
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            "/users",
            {
                "user_id": user_id,
                "user_name": user_name,
                "password": password,
                "address": address,
                "email": email,
                "enabled": enabled,
                "role": role,
            },
        )


def _save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def _save_users_outputs(users: list[dict[str, Any]]) -> None:
    _save_json(OUTPUT_DIR / "users.json", users)
    if not users:
        return
    csv_path = OUTPUT_DIR / "users.csv"
    with csv_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(users[0].keys()))
        writer.writeheader()
        writer.writerows(users)


def _append_jsonl(path: Path, record: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def _build_closure_remark(base_remark: str, agent_status: str | None) -> str:
    clean = (base_remark or os.getenv("UAM_CLOSURE_REMARK", "") or "Serum Automation Agent").strip()
    if agent_status == "already_exists":
        return f"{clean} (User already exists in Stock Management System)"
    return clean


def wait_until_user_logged_out(
    client: RemoteDesktopClient,
    *,
    poll_interval: int = 10,
    timeout_seconds: int | None = None,
) -> dict[str, Any]:
    """Wait until no interactive user is logged into Stock Management System."""
    status = client.app_status()
    if not status.get("logged_in"):
        return status

    _log(
        f"Desktop app currently has an active logged-in user "
        f"(state={status.get('state')!r}, windows={status.get('open_windows')}). "
        f"Waiting for user to log out ..."
    )
    deadline = (time.monotonic() + timeout_seconds) if timeout_seconds else None
    while True:
        if deadline is not None and time.monotonic() >= deadline:
            raise TimeoutError("Timed out waiting for user to log out of desktop application.")
        time.sleep(poll_interval)
        status = client.app_status()
        if not status.get("logged_in"):
            _log(f"Desktop app is now free (state={status.get('state')!r}). Proceeding...")
            return status


def _process_sql_request(
    *,
    selected_row: dict[str, str],
    client: RemoteDesktopClient,
    agent_url: str,
    conn_str: str,
    default_password: str,
    email_domain: str,
    skip_close_uam: bool,
    close_if_exists: bool,
    close_method: str,
    created_by: str,
    auth_provided: str,
    requester_notified: str,
    action_date: str,
    remarks: str,
    submit_approve: bool,
    headless: bool,
    portal_creds: tuple[str, str, str] | None,
    wait_for_logout: bool = True,
    logout_poll_interval: int = 10,
) -> dict[str, Any]:
    """Create a desktop user from one SQL Stage 3 row and close UAM via SP or portal."""
    _save_json(OUTPUT_DIR / "last_sql_request.json", selected_row)
    mapped = map_sql_request_to_agent_user(
        selected_row,
        default_password=default_password,
        email_domain=email_domain,
    )
    if wait_for_logout:
        wait_until_user_logged_out(client, poll_interval=logout_poll_interval)
    _log(f"Creating user {mapped['user_id']!r} ({mapped['user_name']!r}) on desktop agent {agent_url} ...")
    agent_res = client.create_user(**mapped)
    _log(f"Desktop agent response: status={agent_res.get('status')!r}, verified={agent_res.get('verified')}")
    safe_mapped = {**mapped, "password": "***"}

    agent_status = agent_res.get("status")
    final_remark = _build_closure_remark(remarks, agent_status)

    match_name = f"{selected_row.get('FirstName', '')} {selected_row.get('LastName', '')}".strip()
    match_system = selected_row.get("systemid") or selected_row.get("systemname") or ""

    can_close = (
        not skip_close_uam
        and submit_approve
        and bool(agent_res.get("verified"))
        and (
            agent_status == "created"
            or (close_if_exists and agent_status == "already_exists")
        )
    )
    if can_close:
        if close_method == "sp":
            pref_user = portal_creds[1] if portal_creds else os.getenv("PORTAL_USERNAME", "")
            is_auto = not created_by or created_by.lower() == "auto"
            approver = resolve_stage3_approver(
                conn_str,
                parent_id=selected_row.get("Parentid", ""),
                child_id=selected_row.get("Childid", ""),
                preferred_user=pref_user if is_auto else created_by,
                allow_assigned_fallback=is_auto,
            )
            _log(
                f"Closing UAM via dbo.USP_uamclosure (Parentid={selected_row.get('Parentid')}, "
                f"Childid={selected_row.get('Childid')}, CreatedBy={approver!r}, Remark={final_remark!r}) ..."
            )
            uam_result = close_uam_via_sp(
                conn_str,
                sql_row=selected_row,
                app_username=mapped["user_id"],
                app_password=mapped["password"],
                created_by=approver,
                email=mapped["email"],
                authorization_provided=auth_provided,
                requester_notified=requester_notified,
                remark=final_remark,
            )
        else:
            if portal_creds is None:
                raise SystemExit("PORTAL_LOGIN_URL, PORTAL_USERNAME, and PORTAL_PASSWORD are required to close UAM.")
            login_url, p_user, p_pass = portal_creds
            uam_result = close_uam_and_approve(
                login_url=login_url,
                username=p_user,
                password=p_pass,
                sr_no=None,
                match_name=match_name,
                match_system=match_system,
                app_username=mapped["user_id"],
                app_password=mapped["password"],
                authorization_provided=auth_provided,
                requester_notified=requester_notified,
                action_date=action_date,
                remarks=final_remark,
                submit_approve=submit_approve,
                headless=headless,
            )
    elif not skip_close_uam and not submit_approve and close_method == "portal":
        if portal_creds is None:
            raise SystemExit("PORTAL_LOGIN_URL, PORTAL_USERNAME, and PORTAL_PASSWORD are required for --no-approve.")
        login_url, p_user, p_pass = portal_creds
        uam_result = close_uam_and_approve(
            login_url=login_url,
            username=p_user,
            password=p_pass,
            sr_no=None,
            match_name=match_name,
            match_system=match_system,
            app_username=mapped["user_id"],
            app_password=mapped["password"],
            authorization_provided=auth_provided,
            requester_notified=requester_notified,
            action_date=action_date,
            remarks=final_remark,
            submit_approve=False,
            headless=headless,
        )
    else:
        uam_result = {
            "status": "skipped",
            "reason": (
                "skip_close_uam flag set"
                if skip_close_uam
                else "--no-approve set with close-method=sp"
                if not submit_approve
                else f"Desktop agent status was {agent_res.get('status')!r} (verified={agent_res.get('verified')})"
            ),
        }

    result = {
        "processed_at": datetime.now(timezone.utc).isoformat(),
        "source": "sql",
        "parent_id": selected_row.get("Parentid"),
        "child_id": selected_row.get("Childid"),
        "mapped_user": safe_mapped,
        "agent_response": agent_res,
        "uam_closure": uam_result,
    }
    _append_jsonl(OUTPUT_DIR / "watch_history.jsonl", result)
    return result


def run_stage3_watch(
    *,
    conn_str: str,
    client: RemoteDesktopClient,
    agent_url: str,
    category: str = "APPLICATIONS",
    interval_seconds: int = 15,
    once: bool = False,
    max_cycles: int | None = None,
    retry_cooldown_seconds: int = 300,
    default_password: str = "Test@123",
    email_domain: str = "serum.local",
    skip_close_uam: bool = False,
    close_if_exists: bool = True,
    close_method: str = "sp",
    created_by: str = "auto",
    auth_provided: str = "Yes",
    requester_notified: str = "Yes",
    action_date: str = "",
    remarks: str = "Serum Automation Agent",
    submit_approve: bool = True,
    headless: bool = False,
    portal_creds: tuple[str, str, str] | None = None,
    wait_for_logout: bool = True,
    logout_poll_interval: int = 10,
) -> list[dict[str, Any]]:
    """Continuously poll SQL Server for Stage 3 pending Creation rows and automate them."""
    processed_outcomes: list[dict[str, Any]] = []
    # Maps (Parentid, Childid) -> monotonic timestamp until which we skip retrying.
    cooldown_until: dict[tuple[str, str], float] = {}
    cycle = 0

    _log(
        f"Starting Stage 3 watcher (category={category!r}, interval={interval_seconds}s, "
        f"close_method={close_method!r}, wait_for_logout={wait_for_logout}, approve={submit_approve}) ..."
    )
    while True:
        cycle += 1
        now = time.monotonic()
        try:
            rows = fetch_stage3_pending_requests(
                conn_str,
                request_type="Creation",
                category=category,
            )
            active_keys = {(r.get("Parentid", ""), r.get("Childid", "")) for r in rows}
            for k in list(cooldown_until):
                if k not in active_keys:
                    del cooldown_until[k]

            due_rows = [
                r for r in rows
                if cooldown_until.get((r.get("Parentid", ""), r.get("Childid", "")), 0.0) <= now
            ]
            if due_rows:
                _log(f"[Cycle {cycle}] Found {len(due_rows)} Stage 3 pending Creation request(s).")
                if wait_for_logout and not once:
                    status = client.app_status()
                    if status.get("logged_in"):
                        _log(
                            f"[Cycle {cycle}] User is logged into desktop app "
                            f"(windows={status.get('open_windows')}). Waiting for logout..."
                        )
                        due_rows = []
            else:
                _log(f"[Cycle {cycle}] No new Stage 3 pending Creation requests ({len(rows)} cooling down).")

            for row in due_rows:
                key = (row.get("Parentid", ""), row.get("Childid", ""))
                try:
                    res = _process_sql_request(
                        selected_row=row,
                        client=client,
                        agent_url=agent_url,
                        conn_str=conn_str,
                        default_password=default_password,
                        email_domain=email_domain,
                        skip_close_uam=skip_close_uam,
                        close_if_exists=close_if_exists,
                        close_method=close_method,
                        created_by=created_by,
                        auth_provided=auth_provided,
                        requester_notified=requester_notified,
                        action_date=action_date,
                        remarks=remarks,
                        submit_approve=submit_approve,
                        headless=headless,
                        portal_creds=portal_creds,
                        wait_for_logout=wait_for_logout,
                        logout_poll_interval=logout_poll_interval,
                    )
                    processed_outcomes.append(res)
                    print(json.dumps(res, indent=2, ensure_ascii=False), flush=True)
                    cooldown_until[key] = time.monotonic() + retry_cooldown_seconds
                except Exception as exc:
                    _log(f"Error processing {key}: {exc}")
                    cooldown_until[key] = time.monotonic() + min(retry_cooldown_seconds, 60)
        except Exception as exc:
            _log(f"[Cycle {cycle}] Poll error: {exc}")

        if once or (max_cycles is not None and cycle >= max_cycles):
            break
        time.sleep(interval_seconds)

    return processed_outcomes


def _resolve_portal_creds(args: argparse.Namespace) -> tuple[str, str, str]:
    login_url = (args.portal_url or os.getenv("PORTAL_LOGIN_URL", "")).strip()
    username = (args.portal_user or os.getenv("PORTAL_USERNAME", "")).strip()
    password = (args.portal_password or os.getenv("PORTAL_PASSWORD", "")).strip()
    if not login_url or not username or not password:
        raise SystemExit(
            "PORTAL_LOGIN_URL, PORTAL_USERNAME, and PORTAL_PASSWORD are required "
            "(pass flags or set them in controller/.env)."
        )
    return login_url, username, password


def main() -> None:
    _load_dotenv_file(CONTROLLER_DIR / ".env")

    parser = argparse.ArgumentParser(description="Serum Automation Demo - Remote Desktop Controller")
    parser.add_argument("--url", default=os.getenv("AGENT_URL", "").strip())
    parser.add_argument("--api-key", default=os.getenv("AGENT_API_KEY", "").strip())

    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("health", help="Check remote agent connectivity")
    sub.add_parser("status", help="Check if Stock Management System is running and whether a user is logged in")
    sub.add_parser("logout", help="Close/log out of Stock Management System on the remote desktop")
    sub.add_parser("info", help="Fetch desktop, session, app, and DB metadata")
    sub.add_parser("users", help="Fetch all users from the desktop app")
    sub.add_parser("fetch-all", help="Fetch desktop info and all users into output/")
    sub.add_parser("dropdowns", help="Fetch valid User Master dropdown options")

    p_portal = sub.add_parser(
        "portal-requests",
        help="List Creation requests from eAIMS Approvals -> GeneralRequest (default) or MyRequest",
    )
    p_portal.add_argument("--portal-url", default="")
    p_portal.add_argument("--portal-user", default="")
    p_portal.add_argument("--portal-password", default="")
    p_portal.add_argument("--source", default="general", choices=["general", "myrequest"])
    p_portal.add_argument("--status-filter", default="All")
    p_portal.add_argument("--category", default="ALL")
    p_portal.add_argument("--pending-with", default="")
    p_portal.add_argument("--show-browser", action="store_true", help=argparse.SUPPRESS)
    p_portal.add_argument("--headless", action="store_true", help="Run browser in background without showing window")

    p_sql = sub.add_parser(
        "sql-requests",
        help="List Stage 3 pending UAM requests from Encube_PRD_Server SQL database",
    )
    p_sql.add_argument("--db-conn", default="")
    p_sql.add_argument("--request-type", default="Creation")
    p_sql.add_argument("--category", default="ALL")
    p_sql.add_argument("--parent-id", default=None)

    p_create = sub.add_parser(
        "create-user",
        help="Fetch one Creation request (SQL Stage 3 by default when UAM_DB_CONN_STR is set, or portal) and create user on agent",
    )
    p_create.add_argument("--db-conn", default="")
    p_create.add_argument("--parent-id", default=None)
    p_create.add_argument("--portal-url", default="")
    p_create.add_argument("--portal-user", default="")
    p_create.add_argument("--portal-password", default="")
    p_create.add_argument(
        "--source",
        default="",
        choices=["", "sql", "general", "myrequest"],
        help="Request source: sql (default when UAM_DB_CONN_STR is set), general, or myrequest",
    )
    p_create.add_argument("--status-filter", default="All")
    p_create.add_argument("--category", default="APPLICATIONS")
    p_create.add_argument("--pending-with", default="")
    p_create.add_argument("--request-index", type=int, default=0)
    p_create.add_argument("--sr-no", default=None)
    p_create.add_argument(
        "--default-password",
        default=os.getenv("PORTAL_DEFAULT_USER_PASSWORD", "Test@123"),
    )
    p_create.add_argument(
        "--email-domain",
        default=os.getenv("PORTAL_EMAIL_DOMAIN", "serum.local"),
    )
    p_create.add_argument("--show-browser", action="store_true", help=argparse.SUPPRESS)
    p_create.add_argument("--headless", action="store_true", help="Run browser in background without showing window")
    p_create.add_argument(
        "--dry-run",
        action="store_true",
        help="Fetch and map the portal request without calling the desktop agent",
    )
    p_create.add_argument(
        "--skip-close-uam",
        action="store_true",
        help="Create the desktop user without closing/approving the UAM on the portal",
    )
    p_create.add_argument(
        "--close-if-exists",
        action="store_true",
        default=True,
        help=argparse.SUPPRESS,
    )
    p_create.add_argument(
        "--skip-if-exists",
        action="store_true",
        help="Skip closing UAM if the user already exists on the desktop app",
    )
    p_create.add_argument("--auth-provided", default="Yes", choices=["Yes", "No"])
    p_create.add_argument("--requester-notified", default="Yes", choices=["Yes", "No"])
    p_create.add_argument("--action-date", default="")
    p_create.add_argument(
        "--remarks",
        default=os.getenv("UAM_CLOSURE_REMARK", "Serum Automation Agent"),
    )
    p_create.add_argument("--close-method", default="sp", choices=["sp", "portal"])
    p_create.add_argument(
        "--created-by",
        default=os.getenv("UAM_CLOSURE_CREATED_BY", "auto"),
    )
    p_create.add_argument(
        "--no-approve",
        action="store_true",
        help="Fill the ITAdmin UAM fields without clicking Approve",
    )
    p_create.add_argument(
        "--no-wait-for-logout",
        action="store_true",
        help="Do not wait if a user is currently logged into Stock Management System",
    )
    p_create.add_argument("--logout-poll-interval", type=int, default=10)
    # Optional manual overrides (if provided, skips portal fetch unless --sr-no/--request-index)
    p_create.add_argument("--user-id", default="")
    p_create.add_argument("--user-name", default="")
    p_create.add_argument("--password", default="")
    p_create.add_argument("--address", default="")
    p_create.add_argument("--email", default="")
    p_create.add_argument("--enabled", default="", choices=["", "Y", "N"])
    p_create.add_argument("--role", default="")

    p_close = sub.add_parser(
        "close-uam",
        help="Close UAM via dbo.USP_uamclosure (--parent-id) or portal UI (--sr-no)",
    )
    p_close.add_argument("--db-conn", default="")
    p_close.add_argument("--parent-id", default=None)
    p_close.add_argument("--portal-url", default="")
    p_close.add_argument("--portal-user", default="")
    p_close.add_argument("--portal-password", default="")
    p_close.add_argument("--sr-no", default=None)
    p_close.add_argument("--app-username", required=True)
    p_close.add_argument(
        "--app-password",
        default=os.getenv("PORTAL_DEFAULT_USER_PASSWORD", "Test@123"),
    )
    p_close.add_argument("--auth-provided", default="Yes", choices=["Yes", "No"])
    p_close.add_argument("--requester-notified", default="Yes", choices=["Yes", "No"])
    p_close.add_argument("--action-date", default="")
    p_close.add_argument(
        "--remarks",
        default=os.getenv("UAM_CLOSURE_REMARK", "Serum Automation Agent"),
    )
    p_close.add_argument(
        "--created-by",
        default=os.getenv("UAM_CLOSURE_CREATED_BY", "auto"),
    )
    p_close.add_argument("--no-approve", action="store_true")
    p_close.add_argument("--show-browser", action="store_true", help=argparse.SUPPRESS)
    p_close.add_argument("--headless", action="store_true", help="Run browser in background without showing window")

    p_watch = sub.add_parser(
        "watch",
        help="Continuously poll SQL Server for Stage 3 pending Creation requests, create users on agent, and close UAM",
    )
    p_watch.add_argument("--db-conn", default="")
    p_watch.add_argument("--portal-url", default="")
    p_watch.add_argument("--portal-user", default="")
    p_watch.add_argument("--portal-password", default="")
    p_watch.add_argument("--category", default="APPLICATIONS")
    p_watch.add_argument(
        "--interval",
        type=int,
        default=int(os.getenv("POLL_INTERVAL_SECONDS", "15")),
        help="Polling interval in seconds (default: 15)",
    )
    p_watch.add_argument("--once", action="store_true", help="Run one poll cycle and exit")
    p_watch.add_argument("--max-cycles", type=int, default=None)
    p_watch.add_argument("--cooldown", type=int, default=300)
    p_watch.add_argument(
        "--default-password",
        default=os.getenv("PORTAL_DEFAULT_USER_PASSWORD", "Test@123"),
    )
    p_watch.add_argument(
        "--email-domain",
        default=os.getenv("PORTAL_EMAIL_DOMAIN", "serum.local"),
    )
    p_watch.add_argument("--skip-close-uam", action="store_true")
    p_watch.add_argument("--close-if-exists", action="store_true", default=True, help=argparse.SUPPRESS)
    p_watch.add_argument("--skip-if-exists", action="store_true", help="Skip closing UAM if user already exists")
    p_watch.add_argument("--close-method", default="sp", choices=["sp", "portal"])
    p_watch.add_argument(
        "--created-by",
        default=os.getenv("UAM_CLOSURE_CREATED_BY", "auto"),
    )
    p_watch.add_argument("--auth-provided", default="Yes", choices=["Yes", "No"])
    p_watch.add_argument("--requester-notified", default="Yes", choices=["Yes", "No"])
    p_watch.add_argument("--action-date", default="")
    p_watch.add_argument(
        "--remarks",
        default=os.getenv("UAM_CLOSURE_REMARK", "Serum Automation Agent"),
    )
    p_watch.add_argument("--no-approve", action="store_true")
    p_watch.add_argument("--headless", action="store_true")
    p_watch.add_argument(
        "--no-wait-for-logout",
        action="store_true",
        help="Do not wait if a user is currently logged into Stock Management System",
    )
    p_watch.add_argument("--logout-poll-interval", type=int, default=10)

    args = parser.parse_args()

    if args.cmd == "sql-requests":
        conn_str = (args.db_conn or os.getenv("UAM_DB_CONN_STR", "")).strip()
        if not conn_str:
            raise SystemExit("UAM_DB_CONN_STR is required (pass --db-conn or set it in controller/.env).")
        req_type = "" if args.request_type.upper() == "ALL" else args.request_type
        _log(f"Querying Stage 3 pending requests from SQL Server (RequestType={args.request_type}) ...")
        rows = fetch_stage3_pending_requests(
            conn_str,
            request_type=req_type,
            parent_id=args.parent_id,
            category=args.category,
        )
        _save_json(OUTPUT_DIR / "sql_stage3_requests.json", rows)
        print(json.dumps({"source": "sql", "count": len(rows), "requests": rows}, indent=2, ensure_ascii=False))
        return

    if args.cmd == "watch":
        conn_str = (args.db_conn or os.getenv("UAM_DB_CONN_STR", "")).strip()
        if not conn_str:
            raise SystemExit("UAM_DB_CONN_STR is required (pass --db-conn or set it in controller/.env).")
        if not args.url or not args.api_key:
            raise SystemExit("AGENT_URL and AGENT_API_KEY are required in controller/.env.")
        portal_creds = (
            None
            if (args.skip_close_uam or args.close_method == "sp")
            else _resolve_portal_creds(args)
        )
        client = RemoteDesktopClient(base_url=args.url, api_key=args.api_key)
        try:
            run_stage3_watch(
                conn_str=conn_str,
                client=client,
                agent_url=args.url,
                category=args.category,
                interval_seconds=args.interval,
                once=args.once,
                max_cycles=args.max_cycles,
                retry_cooldown_seconds=args.cooldown,
                default_password=args.default_password,
                email_domain=args.email_domain,
                skip_close_uam=args.skip_close_uam,
                close_if_exists=not args.skip_if_exists,
                close_method=args.close_method,
                created_by=args.created_by,
                auth_provided=args.auth_provided,
                requester_notified=args.requester_notified,
                action_date=args.action_date,
                remarks=args.remarks,
                submit_approve=not args.no_approve,
                headless=args.headless,
                portal_creds=portal_creds,
                wait_for_logout=not args.no_wait_for_logout,
                logout_poll_interval=args.logout_poll_interval,
            )
        except KeyboardInterrupt:
            _log("Watcher stopped by user.")
        return

    if args.cmd == "portal-requests":
        login_url, p_user, p_pass = _resolve_portal_creds(args)
        rows = list_creation_requests(
            login_url=login_url,
            username=p_user,
            password=p_pass,
            source=args.source,
            status_filter=args.status_filter,
            category_filter=args.category,
            pending_with_filter=args.pending_with,
            headless=args.headless,
        )
        _save_json(OUTPUT_DIR / "portal_requests.json", rows)
        print(json.dumps({"source": args.source, "count": len(rows), "creation_requests": rows}, indent=2, ensure_ascii=False))
        return

    if args.cmd == "create-user" and not args.user_id:
        conn_str = (args.db_conn or os.getenv("UAM_DB_CONN_STR", "")).strip()
        source = args.source or ("sql" if conn_str else "general")

        if source == "sql" and not (
            args.user_name or args.password or args.address or args.email or args.enabled or args.role or args.dry_run
        ):
            if not args.url or not args.api_key:
                raise SystemExit("AGENT_URL and AGENT_API_KEY are required in controller/.env.")
            _log("Fetching Stage 3 pending Creation requests from SQL Server ...")
            sql_rows = fetch_stage3_pending_requests(
                conn_str,
                request_type="Creation",
                parent_id=args.parent_id,
                category=args.category,
            )
            if not sql_rows:
                raise SystemExit(
                    f"No Stage 3 pending Creation requests found in SQL Server "
                    f"(category={args.category!r}, parent_id={args.parent_id!r})."
                )
            if args.request_index < 0 or args.request_index >= len(sql_rows):
                raise SystemExit(
                    f"request_index={args.request_index} out of range (found {len(sql_rows)} SQL requests)."
                )
            selected_row = sql_rows[args.request_index]
            portal_creds = (
                None
                if (args.skip_close_uam or args.close_method == "sp")
                else _resolve_portal_creds(args)
            )
            client = RemoteDesktopClient(base_url=args.url, api_key=args.api_key)
            output_payload = _process_sql_request(
                selected_row=selected_row,
                client=client,
                agent_url=args.url,
                conn_str=conn_str,
                default_password=args.default_password,
                email_domain=args.email_domain,
                skip_close_uam=args.skip_close_uam,
                close_if_exists=not args.skip_if_exists,
                close_method=args.close_method,
                created_by=args.created_by,
                auth_provided=args.auth_provided,
                requester_notified=args.requester_notified,
                action_date=args.action_date,
                remarks=args.remarks,
                submit_approve=not args.no_approve,
                headless=args.headless,
                portal_creds=portal_creds,
                wait_for_logout=not args.no_wait_for_logout,
                logout_poll_interval=args.logout_poll_interval,
            )
            print(json.dumps(output_payload, indent=2, ensure_ascii=False))
            return

        if source == "sql":
            if not conn_str:
                raise SystemExit("UAM_DB_CONN_STR is required for --source sql.")
            _log("Fetching Stage 3 pending Creation requests from SQL Server ...")
            sql_rows = fetch_stage3_pending_requests(
                conn_str,
                request_type="Creation",
                parent_id=args.parent_id,
                category=args.category,
            )
            if not sql_rows:
                raise SystemExit(
                    f"No Stage 3 pending Creation requests found in SQL Server "
                    f"(category={args.category!r}, parent_id={args.parent_id!r})."
                )
            if args.request_index < 0 or args.request_index >= len(sql_rows):
                raise SystemExit(
                    f"request_index={args.request_index} out of range (found {len(sql_rows)} SQL requests)."
                )
            selected_row = sql_rows[args.request_index]
            _save_json(OUTPUT_DIR / "last_sql_request.json", selected_row)
            mapped = map_sql_request_to_agent_user(
                selected_row,
                default_password=args.default_password,
                email_domain=args.email_domain,
            )
            request_meta: dict[str, Any] = {
                "source": "sql",
                "parent_id": selected_row.get("Parentid"),
                "child_id": selected_row.get("Childid"),
                "sql_request": selected_row,
            }
            match_name = f"{selected_row.get('FirstName', '')} {selected_row.get('LastName', '')}".strip()
            match_system = selected_row.get("systemid") or selected_row.get("systemname") or ""
            sr_no = args.sr_no
            has_close_uam = True
        else:
            login_url, p_user, p_pass = _resolve_portal_creds(args)
            portal_req = fetch_creation_request_detail(
                login_url=login_url,
                username=p_user,
                password=p_pass,
                source=source,
                status_filter=args.status_filter,
                category_filter=args.category,
                pending_with_filter=args.pending_with,
                request_index=args.request_index,
                sr_no=args.sr_no,
                headless=args.headless,
            )
            _save_json(OUTPUT_DIR / "last_portal_request.json", portal_req)
            mapped = map_portal_request_to_agent_user(
                portal_req,
                default_password=args.default_password,
                email_domain=args.email_domain,
            )
            sr_no = portal_req.get("summary_row", {}).get("sr_no")
            request_meta = {
                "source": source,
                "sr_no": sr_no,
                "portal_request": portal_req,
            }
            match_name = portal_req.get("summary_row", {}).get("name", "")
            match_system = portal_req.get("summary_row", {}).get("system_name", "")
            has_close_uam = bool(portal_req.get("has_close_uam_button"))

        if args.user_name:
            mapped["user_name"] = args.user_name
        if args.password:
            mapped["password"] = args.password
        if args.address:
            mapped["address"] = args.address
        if args.email:
            mapped["email"] = args.email
        if args.enabled:
            mapped["enabled"] = args.enabled
        if args.role:
            mapped["role"] = args.role

        if args.dry_run:
            safe_mapped = {**mapped, "password": "***"}
            print(
                json.dumps(
                    {**request_meta, "mapped_user": safe_mapped},
                    indent=2,
                    ensure_ascii=False,
                )
            )
            return

        if not args.url or not args.api_key:
            raise SystemExit("AGENT_URL and AGENT_API_KEY are required in controller/.env.")
        client = RemoteDesktopClient(base_url=args.url, api_key=args.api_key)
        if not args.no_wait_for_logout:
            wait_until_user_logged_out(client, poll_interval=args.logout_poll_interval)
        _log(f"Creating user {mapped['user_id']!r} ({mapped['user_name']!r}) on desktop agent {args.url} ...")
        agent_res = client.create_user(**mapped)
        _log(f"Desktop agent response: status={agent_res.get('status')!r}, verified={agent_res.get('verified')}")
        safe_mapped = {**mapped, "password": "***"}

        uam_result: dict[str, Any]
        agent_status = agent_res.get("status")
        final_remark = _build_closure_remark(args.remarks, agent_status)
        can_close = (
            not args.skip_close_uam
            and has_close_uam
            and (sr_no or match_name)
            and bool(agent_res.get("verified"))
            and (
                agent_status == "created"
                or (not args.skip_if_exists and agent_status == "already_exists")
            )
        )
        if can_close:
            login_url, p_user, p_pass = _resolve_portal_creds(args)
            uam_result = close_uam_and_approve(
                login_url=login_url,
                username=p_user,
                password=p_pass,
                sr_no=str(sr_no) if sr_no else None,
                match_name=match_name,
                match_system=match_system,
                app_username=mapped["user_id"],
                app_password=mapped["password"],
                authorization_provided=args.auth_provided,
                requester_notified=args.requester_notified,
                action_date=args.action_date,
                remarks=final_remark,
                submit_approve=not args.no_approve,
                headless=args.headless,
            )
        else:
            uam_result = {
                "status": "skipped",
                "reason": (
                    "skip_close_uam flag set"
                    if args.skip_close_uam
                    else "Close UAM button not present on this request stage"
                    if not has_close_uam
                    else f"Desktop agent status was {agent_res.get('status')!r} (verified={agent_res.get('verified')})"
                ),
            }

        output_payload = {
            "source": source,
            "mapped_user": safe_mapped,
            "agent_response": agent_res,
            "uam_closure": uam_result,
        }
        if "parent_id" in request_meta:
            output_payload["parent_id"] = request_meta["parent_id"]
            output_payload["child_id"] = request_meta["child_id"]
        if "sr_no" in request_meta:
            output_payload["sr_no"] = request_meta["sr_no"]

        print(json.dumps(output_payload, indent=2, ensure_ascii=False))
        return

    if args.cmd == "close-uam":
        if args.parent_id:
            conn_str = (args.db_conn or os.getenv("UAM_DB_CONN_STR", "")).strip()
            if not conn_str:
                raise SystemExit("UAM_DB_CONN_STR is required when closing UAM with --parent-id.")
            rows = fetch_stage3_pending_requests(conn_str, request_type="", parent_id=args.parent_id)
            if not rows:
                raise SystemExit(f"No Stage 3 pending row found in SQL Server for Parentid={args.parent_id!r}.")
            row = rows[0]
            pref_user = os.getenv("PORTAL_USERNAME", "")
            is_auto = not args.created_by or args.created_by.lower() == "auto"
            approver = resolve_stage3_approver(
                conn_str,
                parent_id=row["Parentid"],
                child_id=row["Childid"],
                preferred_user=pref_user if is_auto else args.created_by,
                allow_assigned_fallback=is_auto,
            )
            uam_res = close_uam_via_sp(
                conn_str,
                sql_row=row,
                app_username=args.app_username,
                app_password=args.app_password,
                created_by=approver,
                authorization_provided=args.auth_provided,
                requester_notified=args.requester_notified,
                remark=args.remarks,
            )
            print(json.dumps(uam_res, indent=2, ensure_ascii=False))
            return

        if not args.sr_no:
            raise SystemExit("Pass either --parent-id (for SP closure) or --sr-no (for portal UI closure).")
        login_url, p_user, p_pass = _resolve_portal_creds(args)
        uam_res = close_uam_and_approve(
            login_url=login_url,
            username=p_user,
            password=p_pass,
            sr_no=args.sr_no,
            app_username=args.app_username,
            app_password=args.app_password,
            authorization_provided=args.auth_provided,
            requester_notified=args.requester_notified,
            action_date=args.action_date,
            remarks=args.remarks,
            submit_approve=not args.no_approve,
            headless=args.headless,
        )
        print(json.dumps(uam_res, indent=2, ensure_ascii=False))
        return

    if not args.url:
        raise SystemExit("AGENT_URL is required (pass --url or set it in controller/.env).")
    if args.cmd != "health" and not args.api_key:
        raise SystemExit("AGENT_API_KEY is required (pass --api-key or set it in controller/.env).")

    client = RemoteDesktopClient(base_url=args.url, api_key=args.api_key)

    if args.cmd == "health":
        print(json.dumps(client.health(), indent=2))
    elif args.cmd == "status":
        print(json.dumps(client.app_status(), indent=2))
    elif args.cmd == "logout":
        print(json.dumps(client.app_logout(), indent=2))
    elif args.cmd == "info":
        info = client.desktop_info()
        _save_json(OUTPUT_DIR / "desktop_info.json", info)
        print(json.dumps(info, indent=2))
    elif args.cmd == "users":
        res = client.list_users()
        _save_users_outputs(res.get("users", []))
        print(json.dumps(res, indent=2, ensure_ascii=False))
    elif args.cmd == "fetch-all":
        info = client.desktop_info()
        _save_json(OUTPUT_DIR / "desktop_info.json", info)
        res = client.list_users()
        _save_users_outputs(res.get("users", []))
        print(json.dumps({"desktop_info": info, "users": res}, indent=2, ensure_ascii=False))
    elif args.cmd == "dropdowns":
        print(json.dumps(client.dropdowns(), indent=2))
    elif args.cmd == "create-user":
        if not args.user_name or not args.password:
            raise SystemExit("When using manual --user-id, --user-name and --password are also required.")
        if not args.no_wait_for_logout:
            wait_until_user_logged_out(client, poll_interval=args.logout_poll_interval)
        res = client.create_user(
            user_id=args.user_id,
            user_name=args.user_name,
            password=args.password,
            address=args.address,
            email=args.email,
            enabled=args.enabled or "Y",
            role=args.role or "Administrator",
        )
        print(json.dumps(res, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
