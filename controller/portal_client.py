"""Playwright client for fetching user creation requests from the eAIMS web portal."""

from __future__ import annotations

import re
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


def _search_my_requests(page: Any, base_url: str, status_filter: str = "All") -> list[dict[str, Any]]:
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
                "view_id": view_link.get_attribute("id") if view_link.count() else None,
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
    }


def list_creation_requests(
    *,
    login_url: str,
    username: str,
    password: str,
    status_filter: str = "All",
    headless: bool = True,
) -> list[dict[str, Any]]:
    """Log into eAIMS and list all rows in MyRequest whose Request Type is Creation."""
    from playwright.sync_api import sync_playwright

    base_url = _portal_base_url(login_url)
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=headless)
        # Wide viewport ensures FooTable keeps all columns and View links visible.
        context = browser.new_context(viewport={"width": 1600, "height": 900})
        page = context.new_page()
        try:
            _login_to_portal(page, login_url, username, password)
            all_rows = _search_my_requests(page, base_url, status_filter=status_filter)
            return [r for r in all_rows if r["request_type"].lower() == "creation"]
        finally:
            browser.close()


def fetch_creation_request_detail(
    *,
    login_url: str,
    username: str,
    password: str,
    status_filter: str = "All",
    request_index: int = 0,
    sr_no: str | None = None,
    headless: bool = True,
) -> dict[str, Any]:
    """Log into eAIMS, pick one Creation request from MyRequest, and return its detail fields."""
    from playwright.sync_api import sync_playwright

    base_url = _portal_base_url(login_url)
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=headless)
        context = browser.new_context(viewport={"width": 1600, "height": 900})
        page = context.new_page()
        try:
            _login_to_portal(page, login_url, username, password)
            all_rows = _search_my_requests(page, base_url, status_filter=status_filter)
            creation_rows = [r for r in all_rows if r["request_type"].lower() == "creation"]
            if not creation_rows:
                raise RuntimeError("No 'Creation' requests found on MyRequest page.")

            if sr_no is not None:
                target = next((r for r in creation_rows if r["sr_no"] == str(sr_no)), None)
                if target is None:
                    raise RuntimeError(f"Creation request with Sr. No. {sr_no!r} not found.")
            else:
                if request_index < 0 or request_index >= len(creation_rows):
                    raise IndexError(
                        f"request_index={request_index} out of range (found {len(creation_rows)} Creation requests)."
                    )
                target = creation_rows[request_index]

            if not target.get("view_id"):
                raise RuntimeError(f"View link not found for Creation request Sr. No. {target['sr_no']}.")

            page.click(f"#{target['view_id']}")
            detail = _read_request_detail(page)
            detail["summary_row"] = target
            detail["approval_status"] = target.get("approval_status", "")
            return detail
        finally:
            browser.close()
