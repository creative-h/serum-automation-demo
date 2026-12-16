"""Pywinauto automation layer for Stock Management System (WinForms)."""

from __future__ import annotations

import os
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agent.config import AgentSettings

WINDOW_TITLE_RE = r"^(Login|Stock Management System|User List|User Master)$"


def _log(msg: str) -> None:
    print(f"[stock_automation] {msg}", flush=True)


def _require_pywinauto():
    try:
        from pywinauto import Application, findwindows

        return Application, findwindows
    except ImportError as exc:
        raise RuntimeError(
            "pywinauto is required on the target desktop. Run setup_agent.ps1 first."
        ) from exc


def _try_focus(win: Any) -> None:
    """Best-effort restore and focus without failing when RDP is minimized."""
    try:
        if win.is_minimized():
            win.restore()
        win.set_focus()
    except Exception:
        pass


def _click_win32_nonblocking(ctrl: Any) -> None:
    """Trigger a Win32 button via BM_CLICK without requiring an active mouse cursor.

    Uses PostMessage so buttons that open modal dialogs (ShowDialog/MessageBox)
    do not block the caller thread. Falls back to click_input() if needed.
    """
    bm_click = 0x00F5
    try:
        wrapper = ctrl.wrapper_object() if hasattr(ctrl, "wrapper_object") else ctrl
        wrapper.post_message(bm_click, 0, 0)
    except Exception:
        ctrl.click_input()


def _click_at_client_coords(win_wrapper: Any, screen_mid: Any) -> None:
    """Post WM_LBUTTONDOWN/UP at screen_mid converted to win_wrapper client coords."""
    w_rect = win_wrapper.rectangle()
    cx = screen_mid.x - w_rect.left
    cy = screen_mid.y - w_rect.top
    lparam = (cy << 16) | (cx & 0xFFFF)
    win_wrapper.post_message(0x0201, 0x0001, lparam)  # WM_LBUTTONDOWN
    time.sleep(0.05)
    win_wrapper.post_message(0x0202, 0x0000, lparam)  # WM_LBUTTONUP


def _open_admin_menu_nonblocking(pid: int, item: Any, Application: Any) -> None:
    """Click Admin menu via PostMessage on menuStrip1 (no mouse cursor), with fallbacks."""
    try:
        mid = item.rectangle().mid_point()
        app_w32 = Application(backend="win32").connect(process=pid, timeout=5)
        strip = app_w32.window(auto_id="frm_Main").child_window(auto_id="menuStrip1").wrapper_object()
        _click_at_client_coords(strip, mid)
        return
    except Exception as exc:
        _log(f"menuStrip1 PostMessage failed ({exc}); trying UIA expand...")

    try:
        item.expand()
        return
    except Exception as exc:
        _log(f"admin_item.expand() failed ({exc}); falling back to click_input...")

    item.click_input()


def _click_dropdown_item_nonblocking(pid: int, item: Any, Application: Any) -> None:
    """Click an open ToolStripDropDown menu item without cross-thread COM or mouse movement."""
    mid = item.rectangle().mid_point()

    app_w32 = Application(backend="win32").connect(process=pid, timeout=5)
    for win in app_w32.windows(visible_only=True):
        w_rect = win.rectangle()
        if (
            w_rect.left <= mid.x <= w_rect.right
            and w_rect.top <= mid.y <= w_rect.bottom
            and win.window_text() == ""
        ):
            _click_at_client_coords(win, mid)
            return

    # Fallbacks if popup window wasn't matched
    try:
        from pywinauto.keyboard import send_keys

        send_keys("{DOWN}{ENTER}")
    except Exception:
        item.click_input()


def capture_error_screenshot(logs_dir: Path, prefix: str = "error") -> str | None:
    """Best-effort screenshot on automation failure for remote diagnostics."""
    try:
        from PIL import ImageGrab

        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        out_path = logs_dir / f"{prefix}_{stamp}.png"
        ImageGrab.grab().save(out_path)
        return str(out_path)
    except Exception:
        return None


def find_app_pid() -> int | None:
    """Return PID of a running StockManagementSystem window if present."""
    _, findwindows = _require_pywinauto()
    elems = findwindows.find_elements(
        title_re=WINDOW_TITLE_RE,
        backend="win32",
        visible_only=False,
    )
    return elems[0].process_id if elems else None


def _get_windows_idle_seconds() -> float | None:
    """Return seconds since last keyboard/mouse input in the current Windows session."""
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class LASTINPUTINFO(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]

        lii = LASTINPUTINFO()
        lii.cbSize = ctypes.sizeof(LASTINPUTINFO)
        if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(lii)):
            return None
        tick_ms = ctypes.windll.kernel32.GetTickCount()
        elapsed_ms = (tick_ms - lii.dwTime) & 0xFFFFFFFF
        return round(elapsed_ms / 1000.0, 2)
    except Exception:
        return None


def _is_process_running(exe_name: str = "StockManagementSystem.exe") -> bool:
    """Check via tasklist if the desktop executable has any active OS process."""
    try:
        res = subprocess.run(
            ["tasklist", "/FI", f"IMAGENAME eq {exe_name}", "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
        return exe_name.lower() in (res.stdout or "").lower()
    except Exception:
        return False


def get_app_status(settings: AgentSettings) -> dict[str, Any]:
    """Check whether StockManagementSystem.exe is running and whether a user is logged in."""
    Application, _ = _require_pywinauto()
    pid = find_app_pid()
    idle_seconds = _get_windows_idle_seconds()

    if not pid:
        proc_running = _is_process_running(Path(settings.exe_path).name)
        return {
            "running": proc_running,
            "logged_in": False,
            "state": "starting_or_background" if proc_running else "not_running",
            "pid": None,
            "open_windows": [],
            "idle_seconds": idle_seconds,
        }

    app_w32 = Application(backend="win32").connect(process=pid, timeout=5)
    open_windows: list[str] = []
    for auto_id in ("frm_Login", "frm_Main", "frm_userlist", "frm_user"):
        try:
            if app_w32.window(auto_id=auto_id).exists(timeout=0.2):
                open_windows.append(auto_id)
        except Exception:
            pass

    logged_in = any(w in open_windows for w in ("frm_Main", "frm_userlist", "frm_user"))
    state = "logged_in" if logged_in else "login_screen"
    return {
        "running": True,
        "logged_in": logged_in,
        "state": state,
        "pid": pid,
        "open_windows": open_windows,
        "idle_seconds": idle_seconds,
    }


def logout_or_close_app(settings: AgentSettings) -> dict[str, Any]:
    """Close StockManagementSystem windows cleanly after an automated run."""
    Application, _ = _require_pywinauto()
    pid = find_app_pid()
    if not pid:
        return {"closed": True, "state": "not_running"}

    app_w32 = Application(backend="win32").connect(process=pid, timeout=5)
    dismiss_popups(app_w32)

    frm_user = app_w32.window(auto_id="frm_user")
    if frm_user.exists(timeout=0.3):
        _click_win32_nonblocking(frm_user.child_window(auto_id="btn_Close"))
        time.sleep(0.4)

    for auto_id in ("frm_userlist", "frm_Main"):
        win = app_w32.window(auto_id=auto_id)
        if win.exists(timeout=0.3):
            win.wrapper_object().post_message(0x0010, 0, 0)  # WM_CLOSE
            time.sleep(0.5)
            dismiss_popups(app_w32)

    frm_login = app_w32.window(auto_id="frm_Login")
    if frm_login.exists(timeout=0.3):
        _click_win32_nonblocking(frm_login.child_window(auto_id="btn_Close"))
        time.sleep(0.5)
        dismiss_popups(app_w32)

    status_after = get_app_status(settings)
    return {"closed": not status_after["logged_in"], **status_after}


def get_or_start_pid(settings: AgentSettings, timeout: int = 15) -> int:
    """Attach to an existing StockManagementSystem window or launch the EXE."""
    pid = find_app_pid()
    if pid:
        return pid

    exe_path = settings.exe_path
    if not Path(exe_path).exists():
        raise FileNotFoundError(f"Executable not found: {exe_path}")

    subprocess.Popen([exe_path], cwd=str(Path(exe_path).parent))
    deadline = time.time() + timeout
    while time.time() < deadline:
        pid = find_app_pid()
        if pid:
            return pid
        time.sleep(0.5)

    raise RuntimeError("Timed out waiting for StockManagementSystem.exe window.")


def ensure_logged_in(pid: int, settings: AgentSettings) -> None:
    """Log into frm_Login if frm_Main is not already open."""
    Application, _ = _require_pywinauto()
    app_uia = Application(backend="uia").connect(process=pid, timeout=10)
    if app_uia.window(auto_id="frm_Main", top_level_only=False).exists(timeout=1):
        return

    app_w32 = Application(backend="win32").connect(process=pid, timeout=10)
    login_win = app_w32.window(auto_id="frm_Login")
    login_win.wait("exists", timeout=10)
    _try_focus(login_win)

    if settings.sms_user:
        login_win.child_window(auto_id="textBox1").set_edit_text(settings.sms_user)
    if settings.sms_pass:
        login_win.child_window(auto_id="textBox2").set_edit_text(settings.sms_pass)

    _click_win32_nonblocking(login_win.child_window(auto_id="btn_Open"))
    app_uia.window(auto_id="frm_Main", top_level_only=False).wait("exists", timeout=15)


def dismiss_popups(app_w32: Any) -> list[list[str]]:
    """Capture text and dismiss any standard Windows #32770 MessageBox popups."""
    messages: list[list[str]] = []
    for dlg in app_w32.windows(class_name="#32770"):
        child_texts = [c.window_text() for c in dlg.children() if c.window_text()]
        messages.append(child_texts)
        dlg_spec = app_w32.window(handle=dlg.handle)
        for btn_title in ("OK", "Yes", "&OK", "&Yes"):
            btn = dlg_spec.child_window(title=btn_title)
            if btn.exists(timeout=0.4):
                _click_win32_nonblocking(btn)
                break
        time.sleep(0.4)
    return messages


def close_user_master_if_open(pid: int) -> None:
    """Close any open popup or modal frm_user dialog before accessing frm_userlist."""
    Application, _ = _require_pywinauto()
    app_w32 = Application(backend="win32").connect(process=pid, timeout=10)
    dismiss_popups(app_w32)
    frm_user = app_w32.window(auto_id="frm_user")
    if frm_user.exists(timeout=0.5):
        _click_win32_nonblocking(frm_user.child_window(auto_id="btn_Close"))
        try:
            frm_user.wait_not("exists", timeout=5)
        except Exception:
            time.sleep(0.5)


def ensure_user_list_open(pid: int) -> Any:
    """Open Admin -> User if frm_userlist is not currently open."""
    Application, _ = _require_pywinauto()
    close_user_master_if_open(pid)
    app_uia = Application(backend="uia").connect(process=pid, timeout=10)
    app_w32 = Application(backend="win32").connect(process=pid, timeout=10)
    user_list = app_uia.window(auto_id="frm_userlist", top_level_only=False)
    if app_w32.window(auto_id="frm_userlist").exists(timeout=0.5):
        return user_list

    main_win = app_uia.window(auto_id="frm_Main", top_level_only=False)
    main_win.wait("exists", timeout=10)
    _try_focus(main_win)
    time.sleep(0.3)

    wrapper = main_win.wrapper_object()
    admin_item = next(
        m
        for m in wrapper.descendants(control_type="MenuItem")
        if m.window_text().strip() == "Admin"
    )
    _log("Expanding Admin menu...")
    _open_admin_menu_nonblocking(pid, admin_item, Application)
    time.sleep(0.5)

    user_item = next(
        m
        for m in admin_item.descendants(control_type="MenuItem")
        if m.window_text().strip() == "User"
    )
    _log("Clicking User menu item via popup PostMessage...")
    _click_dropdown_item_nonblocking(pid, user_item, Application)
    user_list.wait("exists", timeout=10)
    return user_list


def read_cell_value(cell: Any) -> str:
    """Read text from a UIA DataGridView cell across Value/LegacyIAccessible patterns."""
    try:
        val = cell.iface_value.CurrentValue
        if val is not None:
            return str(val)
    except Exception:
        pass
    try:
        val = cell.legacy_properties().get("Value")
        if val is not None:
            return str(val)
    except Exception:
        pass
    return cell.window_text()


def extract_users(settings: AgentSettings, refresh: bool = True) -> list[dict[str, str]]:
    """Extract all users from frm_userlist DataGridView.

    Note: The app's Refresh Grid button does not always reload newly inserted DB rows,
    so refresh=True closes and reopens User List to guarantee fresh rows.
    """
    Application, _ = _require_pywinauto()
    _log("Finding or starting StockManagementSystem...")
    pid = get_or_start_pid(settings)
    _log(f"Connected PID={pid}; ensuring logged in...")
    ensure_logged_in(pid, settings)

    if refresh:
        _log("Closing User Master / User List before refresh...")
        close_user_master_if_open(pid)
        app_w32 = Application(backend="win32").connect(process=pid, timeout=10)
        ul_w32 = app_w32.window(auto_id="frm_userlist")
        if ul_w32.exists(timeout=0.5):
            ul_w32.wrapper_object().post_message(0x0010, 0, 0)  # WM_CLOSE
            try:
                ul_w32.wait_not("exists", timeout=5)
            except Exception:
                time.sleep(0.5)

    _log("Opening Admin -> User...")
    user_list = ensure_user_list_open(pid)
    time.sleep(1.2)
    dismiss_popups(Application(backend="win32").connect(process=pid, timeout=5))
    _log("Reading DataGridView rows...")

    grid = user_list.child_window(auto_id="dataGridView1", control_type="Table").wrapper_object()
    _log("Grid located; fetching row elements...")
    rows = grid.children(control_type="Custom")
    _log(f"Found {len(rows)} row containers; extracting cells...")

    headers: list[str] = []
    users: list[dict[str, str]] = []
    for row in rows:
        title = row.window_text()
        if title == "Top Row":
            headers = [
                h.window_text()
                for h in row.children(control_type="Header")
                if h.window_text() != "Top Left Header Cell"
            ]
        elif title.startswith("Row "):
            values = [read_cell_value(c) for c in row.children(control_type="DataItem")]
            row_dict = dict(zip(headers, values))
            row_dict.pop("Edit", None)
            row_dict.pop("Delete", None)
            if row_dict.get("UserID") in (None, "", "(null)"):
                continue
            users.append(row_dict)

    return users


def _open_user_master(pid: int) -> tuple[Any, Any]:
    Application, _ = _require_pywinauto()
    app_w32 = Application(backend="win32").connect(process=pid, timeout=10)
    frm_user = app_w32.window(auto_id="frm_user")
    if not frm_user.exists(timeout=0.5):
        _log("Opening User Master via Add New User button...")
        ensure_user_list_open(pid)
        ul_w32 = app_w32.window(auto_id="frm_userlist")
        _click_win32_nonblocking(ul_w32.child_window(auto_id="btn_add"))
        frm_user.wait("exists", timeout=10)
    _try_focus(frm_user)
    return app_w32, frm_user


def get_dropdown_options(settings: AgentSettings) -> dict[str, list[str]]:
    """Inspect valid dropdown items on User Master (cmb_Enabled, cmb_Role)."""
    pid = get_or_start_pid(settings)
    ensure_logged_in(pid, settings)
    _, frm_user = _open_user_master(pid)
    try:
        enabled = list(frm_user.child_window(auto_id="cmb_Enabled").item_texts())
        roles = list(frm_user.child_window(auto_id="cmb_Role").item_texts())
        return {"enabled": enabled, "roles": roles}
    finally:
        if frm_user.exists(timeout=1):
            _click_win32_nonblocking(frm_user.child_window(auto_id="btn_Close"))
            time.sleep(0.4)


def create_user(
    settings: AgentSettings,
    *,
    user_id: str,
    user_name: str,
    password: str,
    address: str = "",
    email: str = "",
    enabled: str = "Y",
    role: str = "Administrator",
) -> dict[str, Any]:
    """Create a user via frm_user and verify the new record in User List."""
    pid = get_or_start_pid(settings)
    ensure_logged_in(pid, settings)

    existing = extract_users(settings, refresh=True)
    duplicate = next(
        (u for u in existing if u.get("UserID", "").lower() == user_id.lower()),
        None,
    )
    if duplicate is not None:
        if settings.auto_logout_after_task:
            _log("User already exists; auto-closing StockManagementSystem...")
            logout_or_close_app(settings)
        return {
            "status": "already_exists",
            "created": False,
            "verified": True,
            "popup_messages": [],
            "user": duplicate,
        }

    _log(f"Filling User Master form for {user_id!r}...")
    app_w32, frm_user = _open_user_master(pid)
    frm_user.child_window(auto_id="txt_UserID").set_edit_text(user_id)
    frm_user.child_window(auto_id="txt_UserName").set_edit_text(user_name)
    frm_user.child_window(auto_id="txt_Address").set_edit_text(address)
    frm_user.child_window(auto_id="txt_Password").set_edit_text(password)
    frm_user.child_window(auto_id="txt_MailID").set_edit_text(email)

    frm_user.child_window(auto_id="cmb_Enabled").select(enabled)
    frm_user.child_window(auto_id="cmb_Role").select(role)

    _log("Clicking Save on User Master...")
    _click_win32_nonblocking(frm_user.child_window(auto_id="btn_Save"))
    time.sleep(1.0)

    popups = dismiss_popups(app_w32)
    _log(f"Save popups: {popups}")
    if frm_user.exists(timeout=1):
        _click_win32_nonblocking(frm_user.child_window(auto_id="btn_Close"))
        try:
            frm_user.wait_not("exists", timeout=5)
        except Exception:
            time.sleep(0.5)

    _log("Verifying newly created user in User List...")
    updated = extract_users(settings, refresh=True)
    matched = next(
        (u for u in updated if u.get("UserID", "").lower() == user_id.lower()),
        None,
    )
    if settings.auto_logout_after_task:
        _log("Auto-closing StockManagementSystem after task completion...")
        logout_or_close_app(settings)

    return {
        "status": "created" if matched else "unverified",
        "created": True,
        "verified": matched is not None,
        "popup_messages": popups,
        "user": matched,
    }


def list_live_menu_items(pid: int) -> list[str]:
    """Return top-level and child menu texts from frm_Main if logged in."""
    Application, _ = _require_pywinauto()
    app_uia = Application(backend="uia").connect(process=pid, timeout=5)
    main_win = app_uia.window(auto_id="frm_Main", top_level_only=False)
    if not main_win.exists(timeout=1):
        return []
    wrapper = main_win.wrapper_object()
    return [
        m.window_text()
        for m in wrapper.descendants(control_type="MenuItem")
        if m.window_text() and m.window_text() != "System"
    ]
