"""Local controller client to inspect and trigger automation on the remote desktop."""

from __future__ import annotations

import argparse
import csv
import json
import os
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

CONTROLLER_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = CONTROLLER_DIR.parent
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

    p_create = sub.add_parser("create-user", help="Trigger remote user creation")
    p_create.add_argument("--user-id", required=True)
    p_create.add_argument("--user-name", required=True)
    p_create.add_argument("--password", required=True)
    p_create.add_argument("--address", default="")
    p_create.add_argument("--email", default="")
    p_create.add_argument("--enabled", default="Y", choices=["Y", "N"])
    p_create.add_argument("--role", default="Administrator")

    args = parser.parse_args()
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
        res = client.create_user(
            user_id=args.user_id,
            user_name=args.user_name,
            password=args.password,
            address=args.address,
            email=args.email,
            enabled=args.enabled,
            role=args.role,
        )
        print(json.dumps(res, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
