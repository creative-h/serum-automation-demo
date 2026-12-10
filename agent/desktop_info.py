"""Collects host, session, application, and database metadata for remote discovery."""

from __future__ import annotations

import os
import platform
import socket
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agent.config import AgentSettings
from agent.stock_automation import find_app_pid, list_live_menu_items


def _run_cmd_text(cmd: list[str]) -> str:
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=5)
        return (res.stdout or res.stderr or "").strip()
    except Exception as exc:
        return f"error: {exc}"


def _file_metadata(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"path": str(path), "exists": False}
    stat = path.stat()
    return {
        "path": str(path),
        "exists": True,
        "size_bytes": stat.st_size,
        "modified_at": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(),
    }


def _running_app_processes() -> list[dict[str, Any]]:
    ps_script = (
        "Get-Process StockManagementSystem -ErrorAction SilentlyContinue | "
        "Select-Object Id, SessionId, MainWindowTitle, MainWindowHandle | "
        "ConvertTo-Json -Compress"
    )
    raw = _run_cmd_text(["powershell", "-NoProfile", "-Command", ps_script])
    if not raw or raw.startswith("error:"):
        return []
    import json

    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, list) else [parsed]
    except Exception:
        return []


def _read_access_tables(db_path: Path) -> dict[str, Any]:
    if not db_path.exists():
        return {"status": "db_not_found", "tables": []}
    try:
        import pyodbc
    except ImportError:
        return {"status": "pyodbc_not_installed", "tables": []}

    drivers = [d for d in pyodbc.drivers() if "Access Driver" in d]
    if not drivers:
        return {"status": "access_odbc_driver_not_found", "tables": []}

    conn_str = f"DRIVER={{{drivers[0]}}};DBQ={db_path};"
    try:
        with pyodbc.connect(conn_str, timeout=5, readonly=True) as conn:
            cursor = conn.cursor()
            tables = [
                row.table_name
                for row in cursor.tables(tableType="TABLE")
                if not row.table_name.startswith("MSys")
            ]
        return {"status": "ok", "driver": drivers[0], "tables": tables}
    except Exception as exc:
        return {"status": f"error: {exc}", "tables": []}


def collect_desktop_info(settings: AgentSettings) -> dict[str, Any]:
    """Gather machine, RDP session, StockManagementSystem, and Access DB details."""
    app_dir = settings.app_dir
    subfolders = (
        sorted(p.name for p in app_dir.iterdir() if p.is_dir())
        if app_dir.exists()
        else []
    )
    dlls = (
        sorted(p.name for p in app_dir.glob("*.dll"))
        if app_dir.exists()
        else []
    )

    pid = None
    live_menus: list[str] = []
    try:
        pid = find_app_pid()
        if pid:
            live_menus = list_live_menu_items(pid)
    except Exception:
        pass

    return {
        "collected_at": datetime.now(timezone.utc).isoformat(),
        "machine": {
            "hostname": socket.gethostname(),
            "platform": platform.platform(),
            "windows_user": os.getenv("USERNAME", ""),
            "user_domain": os.getenv("USERDOMAIN", ""),
            "session_name": os.getenv("SESSIONNAME", ""),
            "query_user": _run_cmd_text(["query", "user"]),
        },
        "application": {
            "executable": _file_metadata(Path(settings.exe_path)),
            "app_directory_folders": subfolders,
            "app_directory_dlls": dlls,
            "active_window_pid": pid,
            "running_processes": _running_app_processes(),
            "live_menu_items": live_menus,
        },
        "database": {
            "file": _file_metadata(settings.db_path),
            "access_inspection": _read_access_tables(settings.db_path),
        },
    }
