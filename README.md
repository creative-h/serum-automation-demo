# Serum Automation Demo — Stock Management Desktop Automation

Remote desktop automation demo for **Serum** (`serum-automation-demo`). Connects the **eAIMS** web portal (`http://185.131.55.105:8058/Login`) to the target Windows desktop (`FOXIN-PC`) so user creation requests can be fetched automatically via Playwright and created on **Stock Management System** without manual copy-pasting over RDP.

## Architecture

- **`agent/`** (runs once inside the active interactive RDP session on `FOXIN-PC`):
  - `GET /health` — Connectivity check
  - `GET /desktop-info` — Machine, RDP session, `StockManagementSystem.exe`, live menu items, and `SMSDB.accdb` metadata
  - `GET /users` — Extracts all users from `User List` (`dataGridView1`)
  - `GET /users/dropdowns` — Reads valid `cmb_Enabled` and `cmb_Role` options
  - `POST /users` — Creates a new user in `User Master` (`frm_user`), dismisses popups, and verifies the record in `User List`
- **`controller/`** (runs on your local controller machine):
  - `db_client.py` — Queries `Encube_PRD_Server` SQL Server for Stage 3 pending (`approvar_stage = 3 AND approvar_status = 'P'`) Creation rows after Stage 2 approval
  - `portal_client.py` — Uses Playwright to log into eAIMS, open **Approvals -> General Request** (`/GeneralRequest`, or `/MyRequest` with `--source myrequest`), pick a **Creation** request, and after successful desktop creation click **Close UAM** (`/ITAdmin`) -> fill `Authorization Provided`, `Requester Notified`, `Action Perform date`, `Application Username`, `Password`, `Remarks` -> click **Approve** + e-Signature (`ElectronicSignwithoutRemarks`)
  - `client.py` — Orchestrates SQL Stage 3 / portal extraction + remote desktop agent calls via `X-API-Key` auth

---

## Step 1: One-Time Setup on Target Desktop (`FOXIN-PC`)

1. Copy the `agent\` folder (or clone this repository) to `C:\DesktopAutomationPOC\agent` on `FOXIN-PC`.
2. Open **PowerShell** (as Administrator so the Windows Firewall rule can be added) inside your active RDP session on `FOXIN-PC`:
   ```powershell
   Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
   cd C:\DesktopAutomationPOC\agent
   .\setup_agent.ps1
   ```
3. Note the **`AGENT_API_KEY`** and **`IPAddress`** printed by `setup_agent.ps1`.
4. Start the agent (keep this PowerShell window open inside the active unlocked RDP session so UI automation can access the GUI):
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\start_agent.ps1
   ```

> **Important RDP Note:** UI automation requires an active, unlocked interactive Windows desktop session. Do not run `start_agent.ps1` as a Session 0 Windows Service.

---

## Step 2: Configure & Run on Your Controller Machine

1. Install Playwright and Chromium (once):
   ```powershell
   pip install -r controller/requirements.txt
   playwright install chromium
   ```
2. Copy `controller\.env.example` to `controller\.env` and fill in your agent and portal settings:
   ```ini
   AGENT_URL=http://<FOXIN-PC-IP>:8765
   AGENT_API_KEY=<generated-key>
   PORTAL_LOGIN_URL=http://185.131.55.105:8058/Login
   PORTAL_USERNAME=SuperAdmin
   PORTAL_PASSWORD=<portal-password>
   PORTAL_DEFAULT_USER_PASSWORD=<default-password-for-created-users>
   PORTAL_EMAIL_DOMAIN=serum.local
   UAM_DB_CONN_STR=SERVER=<SQL_HOST>,1433;Initial Catalog=Encube_PRD_Server;uid=<DB_USER>;pwd=<DB_PASSWORD>;
   ```
3. Check agent connectivity and fetch desktop/app details + existing users:
   ```powershell
   python controller/client.py health
   python controller/client.py fetch-all
   ```
4. Preview Stage 3 pending **Creation** requests from SQL Server (or from the web portal):
   ```powershell
   python controller/client.py sql-requests
   python controller/client.py portal-requests
   ```
5. **Automatic continuous mode (`watch`)**: keep the controller running—every 15s it checks SQL Server for Stage 3 pending Creation requests (`approvar_stage = 3 AND approvar_status = 'P'`), creates each new user on `FOXIN-PC`, and closes/approves the request on the portal automatically:
   ```powershell
   python controller/client.py watch
   ```
   Useful optional flags:
   - `--interval 10` — Poll interval in seconds (default: `15`)
   - `--once` — Run one Stage 3 sweep and exit
   - `--category ALL` — Watch all request categories (default: `APPLICATIONS`)
   - `--headless` — Run Chromium in the background when closing UAM
   - `--no-approve` — Fill `/ITAdmin` UAM fields without clicking `Approve`

6. **Single-run mode (`create-user`)**: fetch one Creation request (`--source sql` by default when `UAM_DB_CONN_STR` is set, or `--source general`), create that user on the remote desktop agent, and automatically close UAM + approve on `/ITAdmin`:
   ```powershell
   python controller/client.py create-user
   ```
   Useful optional flags:
   - `--source sql|general|myrequest` — Choose request source (`sql` is default when `UAM_DB_CONN_STR` is set)
   - `--parent-id UP000005338` — Pick a specific SQL request by `Parentid`
   - `--dry-run` — Fetch and map the request without calling the agent or closing UAM
   - `--no-approve` — Fill the `/ITAdmin` UAM closure fields without clicking `Approve`
   - `--skip-close-uam` — Create the user on the desktop app without closing UAM
   - `--request-index 1` or `--sr-no 2` — Pick a specific Creation request row
   - `--headless` — Run Chromium in the background (by default the browser window opens visibly so you can watch every step)
   - `--user-id ... --user-name ... --password ...` — Manual override (skips portal)
7. Or run only the UAM closure step on `/ITAdmin`:
   ```powershell
   python controller/client.py close-uam --sr-no 2 --app-username aakash.k
   ```
