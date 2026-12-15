"""SQL Server client for fetching Stage 3 pending UAM Creation requests."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

STAGE3_PENDING_SQL = """
SELECT DISTINCT
       M.[Parentid],
       D.[Childid],
       M.[RequestCategory],
       D.[location],
       CASE
           WHEN NewRequestType = '' THEN RequestType
           ELSE NewRequestType
       END AS RequestType,
       [ADdocid],
       [FirstName],
       [LastName],
       [Department],
       [JobTitle],
       [JobLocation],
       [EmployeeID],
       [UserHODid],
       [UserHODname],
       [UserHODemailid],
       [Remark],
       [systemdocid],
       [systemname],
       [systemid],
       [systemRole],
       [TrainingDate],
       [DomainType]
FROM [dbo].[UAMDetail] D
INNER JOIN UAMMaster M
    ON D.Parentid = M.Parentid
INNER JOIN UAMWorkflow W
    ON W.Parentid = D.Parentid
    AND W.Childid = D.Childid
    AND W.approvar_stage = 3
    AND W.approvar_status = 'P'
""".strip()


def normalize_odbc_conn_str(raw_conn_str: str) -> str:
    """Normalize .NET-style SQL Server connection strings for pyodbc on Windows."""
    parts = [p.strip() for p in raw_conn_str.strip().split(";") if p.strip()]
    has_driver = any(p.lower().startswith("driver=") for p in parts)
    normalized: list[str] = []

    for part in parts:
        key, sep, val = part.partition("=")
        if not sep:
            continue
        k_lower = key.strip().lower()
        v = val.strip()
        if k_lower == "initial catalog":
            normalized.append(f"DATABASE={v}")
        elif k_lower == "server":
            # Windows SQL Server ODBC driver connects directly via host,port if instance follows port.
            if "," in v and "\\" in v:
                v = v.split("\\", 1)[0]
            normalized.append(f"SERVER={v}")
        elif k_lower in ("uid", "user id"):
            normalized.append(f"UID={v}")
        elif k_lower in ("pwd", "password"):
            normalized.append(f"PWD={v}")
        else:
            normalized.append(f"{key.strip()}={v}")

    if not has_driver:
        normalized.insert(0, "DRIVER={SQL Server}")

    return ";".join(normalized)


def fetch_stage3_pending_requests(
    conn_str: str,
    *,
    request_type: str = "Creation",
    parent_id: str | None = None,
    category: str = "",
) -> list[dict[str, str]]:
    """Query Encube_PRD_Server for Stage 3 pending rows (approvar_stage=3, approvar_status='P')."""
    import pyodbc

    odbc_str = normalize_odbc_conn_str(conn_str)
    with pyodbc.connect(odbc_str, timeout=15) as conn:
        cursor = conn.cursor()
        cursor.execute(STAGE3_PENDING_SQL)
        cols = [col[0] for col in cursor.description]
        rows: list[dict[str, str]] = []
        for raw in cursor.fetchall():
            item = {
                col: (str(val).strip() if val is not None else "")
                for col, val in zip(cols, raw)
            }
            if request_type and item.get("RequestType", "").lower() != request_type.lower():
                continue
            if parent_id and item.get("Parentid", "").lower() != parent_id.strip().lower():
                continue
            if category and category.upper() != "ALL":
                if item.get("RequestCategory", "").upper() != category.upper():
                    continue
            rows.append(item)
        return rows


def map_sql_request_to_agent_user(
    sql_row: dict[str, str],
    *,
    default_password: str = "Test@123",
    email_domain: str = "serum.local",
) -> dict[str, str]:
    """Map a SQL Server Stage 3 Creation row into the desktop agent POST /users schema."""
    first_name = (sql_row.get("FirstName") or "").strip()
    last_name = (sql_row.get("LastName") or "").strip()
    ad_id = (sql_row.get("ADdocid") or "").strip()

    user_name = " ".join(p for p in (first_name, last_name) if p) or ad_id
    if ad_id and ad_id.upper() != "NA":
        user_id = ad_id
    else:
        raw_id = re.sub(r"[^a-zA-Z0-9_]", "", f"{first_name}{last_name}").lower()
        user_id = raw_id or "uamuser"

    department = (sql_row.get("Department") or "").strip()
    job_location = (sql_row.get("JobLocation") or sql_row.get("location") or "").strip()
    address = ", ".join(
        p for p in (department, job_location) if p and p.upper() != "NA"
    )

    raw_role = (sql_row.get("systemRole") or "").strip().lower()
    role = "Administrator" if raw_role in ("admin", "administrator") else "Normal"

    hod_email = (sql_row.get("UserHODemailid") or "").strip()
    if hod_email and hod_email.upper() != "NA" and "@" in hod_email:
        email = hod_email
    else:
        email_local = re.sub(r"[^a-zA-Z0-9._-]", "", user_id.lower()) or "user"
        email = f"{email_local}@{email_domain}"

    return {
        "user_id": user_id,
        "user_name": user_name,
        "password": default_password,
        "address": address,
        "email": email,
        "enabled": "Y",
        "role": role,
    }


def resolve_stage3_approver(
    conn_str: str,
    *,
    parent_id: str,
    child_id: str,
    preferred_user: str = "",
    allow_assigned_fallback: bool = True,
) -> str:
    """Return an authorized Stage 3 approver ADID for (parent_id, child_id)."""
    import pyodbc

    odbc_str = normalize_odbc_conn_str(conn_str)
    sql = """
    SELECT approvar_id
    FROM UAMWorkflow
    WHERE Parentid = ?
      AND Childid = ?
      AND approvar_stage = 3
      AND approvar_status = 'P'
    ORDER BY approvar_id
    """
    auth_sql = """
    SELECT ADID FROM (
        SELECT approvar_id AS ADID FROM UAMWorkflow
        WHERE Parentid = ? AND Childid = ? AND approvar_id = ? AND approvar_status = 'P'
        UNION ALL
        SELECT ToUserNTId AS ADID FROM Tbl_DeligationUserInfo
        WHERE ToUserNTId = ? AND [status] = 'A'
          AND FromUserNTId IN (
              SELECT approvar_id FROM UAMWorkflow
              WHERE Parentid = ? AND Childid = ? AND approvar_status = 'P'
          )
        UNION ALL
        SELECT proxyuserid AS ADID FROM proxyuser
        WHERE proxyuserid = ? AND [status] = 'A'
          AND FromDate <= GETDATE() AND ToDate >= GETDATE()
          AND Designeeuserid IN (
              SELECT approvar_id FROM UAMWorkflow
              WHERE Parentid = ? AND Childid = ? AND approvar_status = 'P'
          )
    ) AS tab
    """
    pid = parent_id.strip()
    cid = child_id.strip()
    pref = preferred_user.strip()

    with pyodbc.connect(odbc_str, timeout=15) as conn:
        cursor = conn.cursor()
        if pref:
            cursor.execute(auth_sql, (pid, cid, pref, pref, pid, cid, pref, pid, cid))
            if cursor.fetchone():
                return pref
            if not allow_assigned_fallback:
                return pref

        cursor.execute(sql, (pid, cid))
        approvers = [str(row[0]).strip() for row in cursor.fetchall() if row[0]]

    if not approvers:
        raise RuntimeError(
            f"No Stage 3 pending approver found in UAMWorkflow for ({parent_id!r}, {child_id!r})."
        )
    return approvers[0]


def close_uam_via_sp(
    conn_str: str,
    *,
    sql_row: dict[str, str],
    app_username: str,
    app_password: str,
    created_by: str,
    email: str = "",
    authorization_provided: str = "Yes",
    requester_notified: str = "Yes",
    remark: str = "Serum Automation Agent",
    action_dt: datetime | None = None,
) -> dict[str, Any]:
    """Close a Stage 3 UAM request by executing [dbo].[USP_uamclosure]."""
    import pyodbc

    now = action_dt or datetime.now()
    # USP_uamclosure converts @CreatedOn with SQL style 106 (dd mon yyyy).
    created_on_str = now.strftime("%d %b %Y")
    parent_id = (sql_row.get("Parentid") or "").strip()
    child_id = (sql_row.get("Childid") or "").strip()
    request_category = (sql_row.get("RequestCategory") or "").strip()
    user_ad_id = (sql_row.get("ADdocid") or app_username).strip()
    user_email = (email or sql_row.get("UserHODemailid") or "NA").strip()
    location = (sql_row.get("location") or sql_row.get("JobLocation") or "").strip()
    final_remark = (remark or "Serum Automation Agent").strip()

    odbc_str = normalize_odbc_conn_str(conn_str)
    exec_sql = """
    SET NOCOUNT ON;
    EXEC [dbo].[USP_uamclosure]
        @Parentid = ?,
        @childid = ?,
        @RequestCategory = ?,
        @Useradid = ?,
        @Useremailid = ?,
        @Userdistributionlist = ?,
        @Authorization_Provided = ?,
        @Requester_notified = ?,
        @Requester_notified_date = ?,
        @ApplicationUserid = ?,
        @Office_Phone = ?,
        @remark = ?,
        @CreatedBy = ?,
        @CreatedOn = ?,
        @Location = ?,
        @Password = ?;
    """
    params = (
        parent_id,
        child_id,
        request_category,
        user_ad_id,
        user_email,
        "NA",
        authorization_provided,
        requester_notified,
        now,
        app_username,
        "NA",
        final_remark,
        created_by.strip(),
        created_on_str,
        location,
        app_password,
    )

    with pyodbc.connect(odbc_str, timeout=20) as conn:
        cursor = conn.cursor()
        cursor.execute(exec_sql, params)
        conn.commit()

    return {
        "status": "closed_via_sp",
        "procedure": "dbo.USP_uamclosure",
        "parent_id": parent_id,
        "child_id": child_id,
        "request_category": request_category,
        "application_username": app_username,
        "authorization_provided": authorization_provided,
        "requester_notified": requester_notified,
        "created_by": created_by.strip(),
        "created_on": created_on_str,
        "remark": final_remark,
    }
