"""Local controller client to inspect and trigger automation on the remote desktop."""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

CONTROLLER_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = CONTROLLER_DIR.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from controller.portal_client import (
    fetch_creation_request_detail,
    list_creation_requests,
    map_portal_request_to_agent_user,
)

OUTPUT_DIR = PROJECT_ROOT / "output"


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
    sub.add_parser("info", help="Fetch desktop, session, app, and DB metadata")
    sub.add_parser("users", help="Fetch all users from the desktop app")
    sub.add_parser("fetch-all", help="Fetch desktop info and all users into output/")
    sub.add_parser("dropdowns", help="Fetch valid User Master dropdown options")

    p_portal = sub.add_parser(
        "portal-requests",
        help="List Creation requests from eAIMS MyRequest page",
    )
    p_portal.add_argument("--portal-url", default="")
    p_portal.add_argument("--portal-user", default="")
    p_portal.add_argument("--portal-password", default="")
    p_portal.add_argument("--status-filter", default="All")
    p_portal.add_argument("--show-browser", action="store_true")

    p_create = sub.add_parser(
        "create-user",
        help="Fetch one Creation request from eAIMS portal (default) or use manual flags, then create user on agent",
    )
    p_create.add_argument("--portal-url", default="")
    p_create.add_argument("--portal-user", default="")
    p_create.add_argument("--portal-password", default="")
    p_create.add_argument("--status-filter", default="All")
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
    p_create.add_argument("--show-browser", action="store_true")
    p_create.add_argument(
        "--dry-run",
        action="store_true",
        help="Fetch and map the portal request without calling the desktop agent",
    )
    # Optional manual overrides (if provided, skips portal fetch unless --sr-no/--request-index)
    p_create.add_argument("--user-id", default="")
    p_create.add_argument("--user-name", default="")
    p_create.add_argument("--password", default="")
    p_create.add_argument("--address", default="")
    p_create.add_argument("--email", default="")
    p_create.add_argument("--enabled", default="", choices=["", "Y", "N"])
    p_create.add_argument("--role", default="")

    args = parser.parse_args()

    if args.cmd == "portal-requests":
        login_url, p_user, p_pass = _resolve_portal_creds(args)
        rows = list_creation_requests(
            login_url=login_url,
            username=p_user,
            password=p_pass,
            status_filter=args.status_filter,
            headless=not args.show_browser,
        )
        _save_json(OUTPUT_DIR / "portal_requests.json", rows)
        print(json.dumps({"count": len(rows), "creation_requests": rows}, indent=2, ensure_ascii=False))
        return

    if args.cmd == "create-user" and not args.user_id:
        login_url, p_user, p_pass = _resolve_portal_creds(args)
        portal_req = fetch_creation_request_detail(
            login_url=login_url,
            username=p_user,
            password=p_pass,
            status_filter=args.status_filter,
            request_index=args.request_index,
            sr_no=args.sr_no,
            headless=not args.show_browser,
        )
        _save_json(OUTPUT_DIR / "last_portal_request.json", portal_req)
        mapped = map_portal_request_to_agent_user(
            portal_req,
            default_password=args.default_password,
            email_domain=args.email_domain,
        )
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
                    {"portal_request": portal_req, "mapped_user": safe_mapped},
                    indent=2,
                    ensure_ascii=False,
                )
            )
            return

        if not args.url or not args.api_key:
            raise SystemExit("AGENT_URL and AGENT_API_KEY are required in controller/.env.")
        client = RemoteDesktopClient(base_url=args.url, api_key=args.api_key)
        agent_res = client.create_user(**mapped)
        safe_mapped = {**mapped, "password": "***"}
        print(
            json.dumps(
                {
                    "source": "eAIMS_portal",
                    "sr_no": portal_req.get("summary_row", {}).get("sr_no"),
                    "mapped_user": safe_mapped,
                    "agent_response": agent_res,
                },
                indent=2,
                ensure_ascii=False,
            )
        )
        return

    if not args.url:
        raise SystemExit("AGENT_URL is required (pass --url or set it in controller/.env).")
    if args.cmd != "health" and not args.api_key:
        raise SystemExit("AGENT_API_KEY is required (pass --api-key or set it in controller/.env).")

    client = RemoteDesktopClient(base_url=args.url, api_key=args.api_key)

    if args.cmd == "health":
        print(json.dumps(client.health(), indent=2))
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
