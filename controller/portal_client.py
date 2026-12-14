"""Playwright client for fetching user creation requests from the eAIMS web portal."""

from __future__ import annotations

import re
import time
from typing import Any
from urllib.parse import urlsplit


def _portal_base_url(login_url: str) -> str:
    parts = urlsplit(login_url.strip())
    return f"{parts.scheme}://{parts.netloc}"


def map_portal_request_to_agent_user(
    portal_request: dict[str, Any],
    *,
    default_password: str = "Test@123",
    email_domain: str = "serum.local",
) -> dict[str, str]:
    """Map an extracted eAIMS Creation request into the desktop agent POST /users schema."""
    first_name = (portal_request.get("first_name") or "").strip()
    last_name = (portal_request.get("last_name") or "").strip()
    ad_id = (portal_request.get("employee_ad_id") or "").strip()

    user_name = " ".join(p for p in (first_name, last_name) if p) or ad_id
    if ad_id and ad_id.upper() != "NA":
        user_id = ad_id
    else:
        raw_id = re.sub(r"[^a-zA-Z0-9_]", "", f"{first_name}{last_name}").lower()
        user_id = raw_id or "portaluser"

    department = (portal_request.get("department") or "").strip()
    job_location = (portal_request.get("job_location") or "").strip()
    address = ", ".join(
        p for p in (department, job_location) if p and p.upper() != "NA"
    )

    systems = portal_request.get("systems") or []
    raw_role = ""
    if systems:
        raw_role = (systems[0].get("system_role") or "").strip()
    role = "Administrator" if raw_role.lower() in ("admin", "administrator") else "Normal"

    approval_status = (portal_request.get("approval_status") or "").strip().lower()
    enabled = "N" if approval_status in ("rejected", "cancelled") else "Y"

    portal_email = (portal_request.get("email") or "").strip()
    if portal_email and portal_email.upper() != "NA" and "@" in portal_email:
        email = portal_email
    else:
        email_local = re.sub(r"[^a-zA-Z0-9._-]", "", user_id.lower()) or "user"
        email = f"{email_local}@{email_domain}"

    return {
        "user_id": user_id,
        "user_name": user_name,
        "password": default_password,
        "address": address,
        "email": email,
        "enabled": enabled,
        "role": role,
    }


def _login_to_portal(page: Any, login_url: str, username: str, password: str) -> None:
    page.goto(login_url, wait_until="domcontentloaded", timeout=30000)
    page.fill("#txtlusrid", username)
    page.fill("#txtlpwd", password)
    page.click("#btn_llogin")
    page.wait_for_load_state("networkidle", timeout=30000)

    if "/Login" in page.url and "/Dashboard" not in page.url:
        err_el = page.locator("#lblMessage")
        err_text = err_el.inner_text().strip() if err_el.count() else ""
        raise RuntimeError(f"Portal login failed at {page.url}: {err_text or 'Invalid credentials'}")


def _search_general_requests(
    page: Any,
    base_url: str,
    request_type: str = "Creation",
) -> list[dict[str, Any]]:
    """Fetch rows from Approvals -> GeneralRequest (/GeneralRequest)."""
    page.goto(f"{base_url}/GeneralRequest", wait_until="domcontentloaded", timeout=30000)
    page.wait_for_selector("#ctl00_ContentPlaceHolder1_drpRequestType", timeout=15000)

    if request_type:
        page.select_option("#ctl00_ContentPlaceHolder1_drpRequestType", value=request_type)

    with page.expect_navigation(wait_until="domcontentloaded", timeout=30000):
        page.click("#ctl00_ContentPlaceHolder1_btnShow")
    page.wait_for_load_state("networkidle", timeout=20000)

    grid = page.locator("#ctl00_ContentPlaceHolder1_grid_data tbody tr")
    if not grid.count():
        return []

    results: list[dict[str, Any]] = []
    for idx in range(grid.count()):
        row = grid.nth(idx)
        cells = row.locator("td")
        if cells.count() < 9:
            continue
        texts = [cells.nth(i).inner_text().strip() for i in range(cells.count())]
        select_link = row.locator('a[id$="_lnkDelete"]')
        results.append(
            {
                "source": "GeneralRequest",
                "row_index": idx,
                "sr_no": texts[0],
                "request_type": texts[1],
                "location": texts[2],
                "name": texts[3],
                "system_name": texts[4],
                "request_category": texts[5],
                "pending_with": texts[6],
                "pending_since": texts[7],
                "locked_by": texts[8],
                "action_id": select_link.get_attribute("id") if select_link.count() else None,
            }
        )
    return results


def _search_my_requests(page: Any, base_url: str, status_filter: str = "All") -> list[dict[str, Any]]:
    """Fetch rows from MyRequest (/MyRequest) — requests created by the logged-in user."""
    page.goto(f"{base_url}/MyRequest", wait_until="domcontentloaded", timeout=30000)
    page.wait_for_selector("#ctl00_ContentPlaceHolder1_ddl_proxy", timeout=15000)

    if status_filter:
        page.select_option("#ctl00_ContentPlaceHolder1_ddl_proxy", value=status_filter)

    with page.expect_navigation(wait_until="domcontentloaded", timeout=30000):
        page.click("#ctl00_ContentPlaceHolder1_Button1")
    page.wait_for_load_state("networkidle", timeout=20000)
    page.wait_for_selector("#ctl00_ContentPlaceHolder1_grid_data tbody tr", timeout=20000)

    rows = page.locator("#ctl00_ContentPlaceHolder1_grid_data tbody tr")
    results: list[dict[str, Any]] = []
    for idx in range(rows.count()):
        row = rows.nth(idx)
        cells = row.locator("td")
        if cells.count() < 10:
            continue
        texts = [cells.nth(i).inner_text().strip() for i in range(cells.count())]
        view_link = row.locator('a[id$="_View"]')
        results.append(
            {
                "source": "MyRequest",
                "row_index": idx,
                "sr_no": texts[0],
                "location": texts[1],
                "first_name": texts[2],
                "last_name": texts[3],
                "request_category": texts[4],
                "request_type": texts[5],
                "system_name": texts[6],
                "approval_status": texts[7],
                "status": texts[9],
                "action_id": view_link.get_attribute("id") if view_link.count() else None,
            }
        )
    return results


def _input_val(page: Any, selector: str) -> str:
    loc = page.locator(selector)
    if not loc.count():
        return ""
    return (loc.input_value() or "").strip()


def _span_text(row: Any, suffix: str) -> str:
    loc = row.locator(f'span[id$="{suffix}"]')
    if not loc.count():
        return ""
    return loc.first.inner_text().strip()


def _read_request_detail(page: Any) -> dict[str, Any]:
    page.wait_for_selector("#ctl00_ContentPlaceHolder1_txt_app_empntid", timeout=20000)

    systems: list[dict[str, str]] = []
    sys_rows = page.locator("#ctl00_ContentPlaceHolder1_datagridview tbody tr")
    for idx in range(sys_rows.count()):
        r = sys_rows.nth(idx)
        if not r.locator('span[id$="_Lblsystemid"]').count():
            continue
        tds = r.locator("td")
        systems.append(
            {
                "location": tds.nth(0).inner_text().strip() if tds.count() else "",
                "system_id": _span_text(r, "_Lblsystemid"),
                "system_name": _span_text(r, "_LblSysName"),
                "system_module": _span_text(r, "_LblSysModule"),
                "system_role": _span_text(r, "_SysRole"),
                "training_date": _span_text(r, "_UserTrainingDate"),
                "category": _span_text(r, "_EpiqCategory"),
                "old_system_role": _span_text(r, "_oldsystemRole"),
                "plant_code": _span_text(r, "_PlantCode"),
            }
        )

    remark_loc = page.locator("#ctl00_ContentPlaceHolder1_txt_remark")
    remark = remark_loc.input_value().strip() if remark_loc.count() else ""

    return {
        "detail_url": page.url,
        "request_type": _input_val(page, "#ctl00_ContentPlaceHolder1_txtRequestType"),
        "department": _input_val(page, "#ctl00_ContentPlaceHolder1_txt_app_department"),
        "request_category": _input_val(page, "#ctl00_ContentPlaceHolder1_txt_app_reqcat"),
        "job_location": _input_val(page, "#ctl00_ContentPlaceHolder1_txt_app_jobloc"),
        "first_name": _input_val(page, "#ctl00_ContentPlaceHolder1_txt_app_fn"),
        "last_name": _input_val(page, "#ctl00_ContentPlaceHolder1_txt_app_ln"),
        "user_hod_name": _input_val(page, "#ctl00_ContentPlaceHolder1_txt_app_userhodname"),
        "employee_code": _input_val(page, "#ctl00_ContentPlaceHolder1_txt_app_empcode"),
        "employee_ad_id": _input_val(page, "#ctl00_ContentPlaceHolder1_txt_app_empntid"),
        "designation": _input_val(page, "#ctl00_ContentPlaceHolder1_txt_app_designation"),
        "requester_remark": remark,
        "systems": systems,
        "has_close_uam_button": page.locator("#ctl00_ContentPlaceHolder1_btn_close").count() > 0,
        "has_approve_button": page.locator("#ctl00_ContentPlaceHolder1_bttn_frmapplication_submit").count() > 0,
    }


def list_creation_requests(
    *,
    login_url: str,
    username: str,
    password: str,
    source: str = "general",
    status_filter: str = "All",
    category_filter: str = "",
    pending_with_filter: str = "",
    headless: bool = True,
) -> list[dict[str, Any]]:
    """Log into eAIMS and list Creation requests from GeneralRequest (default) or MyRequest."""
    from playwright.sync_api import sync_playwright

    base_url = _portal_base_url(login_url)
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=headless)
        # Wide viewport ensures FooTable keeps all columns and Select/View links visible.
        context = browser.new_context(viewport={"width": 1600, "height": 900})
        page = context.new_page()
        try:
            _login_to_portal(page, login_url, username, password)
            if source == "myrequest":
                all_rows = _search_my_requests(page, base_url, status_filter=status_filter)
            else:
                all_rows = _search_general_requests(page, base_url, request_type="Creation")

            filtered = [r for r in all_rows if r["request_type"].lower() == "creation"]
            if category_filter and category_filter.upper() != "ALL":
                filtered = [
                    r for r in filtered
                    if r.get("request_category", "").upper() == category_filter.upper()
                ]
            if pending_with_filter:
                filtered = [
                    r for r in filtered
                    if pending_with_filter.lower() in r.get("pending_with", "").lower()
                ]
            return filtered
        finally:
            browser.close()


def fetch_creation_request_detail(
    *,
    login_url: str,
    username: str,
    password: str,
    source: str = "general",
    status_filter: str = "All",
    category_filter: str = "APPLICATIONS",
    pending_with_filter: str = "",
    request_index: int = 0,
    sr_no: str | None = None,
    peek_itadmin_email: bool = True,
    headless: bool = True,
) -> dict[str, Any]:
    """Log into eAIMS, pick one Creation request, and return its detail fields."""
    from playwright.sync_api import sync_playwright

    base_url = _portal_base_url(login_url)
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=headless)
        context = browser.new_context(viewport={"width": 1600, "height": 900})
        page = context.new_page()
        try:
            _login_to_portal(page, login_url, username, password)
            if source == "myrequest":
                all_rows = _search_my_requests(page, base_url, status_filter=status_filter)
            else:
                all_rows = _search_general_requests(page, base_url, request_type="Creation")

            creation_rows = [r for r in all_rows if r["request_type"].lower() == "creation"]
            if sr_no is not None:
                target = next((r for r in creation_rows if r["sr_no"] == str(sr_no)), None)
                if target is None:
                    raise RuntimeError(f"Creation request with Sr. No. {sr_no!r} not found.")
            else:
                if category_filter and category_filter.upper() != "ALL":
                    creation_rows = [
                        r for r in creation_rows
                        if r.get("request_category", "").upper() == category_filter.upper()
                    ]
                if pending_with_filter:
                    creation_rows = [
                        r for r in creation_rows
                        if pending_with_filter.lower() in r.get("pending_with", "").lower()
                    ]
                if not creation_rows:
                    raise RuntimeError(
                        f"No matching 'Creation' requests found in {source} "
                        f"(category={category_filter!r}, pending_with={pending_with_filter!r})."
                    )
                if request_index < 0 or request_index >= len(creation_rows):
                    raise IndexError(
                        f"request_index={request_index} out of range (found {len(creation_rows)} requests)."
                    )
                target = creation_rows[request_index]

            if not target.get("action_id"):
                raise RuntimeError(f"Select/View link not found for Sr. No. {target['sr_no']}.")

            with page.expect_navigation(wait_until="domcontentloaded", timeout=30000):
                page.click(f"#{target['action_id']}")
            detail = _read_request_detail(page)
            detail["summary_row"] = target
            detail["approval_status"] = target.get("approval_status") or target.get("pending_with", "")

            if peek_itadmin_email and detail.get("has_close_uam_button"):
                with page.expect_navigation(wait_until="domcontentloaded", timeout=30000):
                    page.click("#ctl00_ContentPlaceHolder1_btn_close")
                page.wait_for_selector("#ctl00_ContentPlaceHolder1_bttn_frm_save", timeout=20000)
                detail["email"] = _input_val(page, "#ctl00_ContentPlaceHolder1_txt_sun_emailadd")

            return detail
        finally:
            browser.close()


def close_uam_and_approve(
    *,
    login_url: str,
    username: str,
    password: str,
    sr_no: str,
    app_username: str,
    app_password: str,
    authorization_provided: str = "Yes",
    requester_notified: str = "Yes",
    action_date: str = "",
    remarks: str = "",
    submit_approve: bool = True,
    headless: bool = True,
) -> dict[str, Any]:
    """Open GeneralRequest -> Select -> Close UAM (/ITAdmin), fill UAM fields, and Approve."""
    from playwright.sync_api import sync_playwright

    base_url = _portal_base_url(login_url)
    final_remarks = remarks.strip() or f"User {app_username} created in Stock Management System."
    alerts: list[str] = []

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=headless)
        context = browser.new_context(viewport={"width": 1600, "height": 900})
        page = context.new_page()
        page.on("dialog", lambda d: (alerts.append(d.message), d.accept()))
        try:
            _login_to_portal(page, login_url, username, password)
            rows = _search_general_requests(page, base_url, request_type="Creation")
            target = next((r for r in rows if r["sr_no"] == str(sr_no)), None)
            if target is None or not target.get("action_id"):
                raise RuntimeError(
                    f"Creation request Sr. No. {sr_no!r} not found in GeneralRequest."
                )

            with page.expect_navigation(wait_until="domcontentloaded", timeout=30000):
                page.click(f"#{target['action_id']}")

            close_btn = page.locator("#ctl00_ContentPlaceHolder1_btn_close")
            close_btn.wait_for(state="visible", timeout=15000)
            with page.expect_navigation(wait_until="domcontentloaded", timeout=30000):
                close_btn.click()

            page.wait_for_selector("#ctl00_ContentPlaceHolder1_bttn_frm_save", timeout=20000)
            page.select_option("#ctl00_ContentPlaceHolder1_ddl_authorization", value=authorization_provided)
            page.select_option("#ctl00_ContentPlaceHolder1_ddl_requester", value=requester_notified)

            if action_date.strip():
                page.eval_on_selector(
                    "#ctl00_ContentPlaceHolder1_txt_date",
                    "(el, v) => { el.removeAttribute('readonly'); el.value = v; }",
                    action_date.strip(),
                )
            else:
                page.click("#ctl00_ContentPlaceHolder1_txt_date")
                today_link = page.locator("#ui-datepicker-div .ui-datepicker-today a")
                today_link.wait_for(state="visible", timeout=10000)
                today_link.click()

            date_used = _input_val(page, "#ctl00_ContentPlaceHolder1_txt_date")
            page.fill("#ctl00_ContentPlaceHolder1_txt_app_username", app_username)
            page.fill("#ctl00_ContentPlaceHolder1_txt_Pass", app_password)
            page.fill("#ctl00_ContentPlaceHolder1_txt_ad_remark", final_remarks)

            if submit_approve:
                page.click("#ctl00_ContentPlaceHolder1_bttn_frm_save")
                iframe_el = page.locator("iframe.fancybox-iframe")
                iframe_el.wait_for(state="visible", timeout=15000)
                frame = page.frame_locator("iframe.fancybox-iframe")
                frame.locator("#txt_usrid").fill(username)
                frame.locator("#txt_pwd").fill(password)
                frame.locator("#btn_esign").click()
                page.wait_for_load_state("networkidle", timeout=25000)
                time.sleep(1.5)

            return {
                "status": "approved" if submit_approve else "filled_not_approved",
                "sr_no": str(sr_no),
                "authorization_provided": authorization_provided,
                "requester_notified": requester_notified,
                "action_perform_date": date_used,
                "application_username": app_username,
                "remarks": final_remarks,
                "alerts": alerts,
                "final_url": page.url,
            }
        finally:
            browser.close()
