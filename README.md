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
  - `portal_client.py` — Uses Playwright to log into eAIMS, open **My Request**, pick a **Creation** request, and map its fields (`Employee AD Id`, `First Name`, `Last Name`, `Department`, `Job Location`, `System Role`) to the desktop agent payload
  - `client.py` — Orchestrates portal extraction + remote desktop agent calls via `X-API-Key` auth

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
   ```
3. Check agent connectivity and fetch desktop/app details + existing users:
   ```powershell
   python controller/client.py health
   python controller/client.py fetch-all
   ```
4. Preview **Creation** requests from eAIMS **My Request**:
   ```powershell
   python controller/client.py portal-requests
   ```
5. Fetch one Creation request from eAIMS and create that user on the remote desktop agent:
   ```powershell
   python controller/client.py create-user
   ```
   Useful optional flags:
   - `--dry-run` — Fetch and map the portal request without calling the agent
   - `--request-index 1` or `--sr-no 2` — Pick a specific Creation request row
   - `--show-browser` — Watch Chromium perform the login and request extraction
   - `--user-id ... --user-name ... --password ...` — Manual override (skips portal)
